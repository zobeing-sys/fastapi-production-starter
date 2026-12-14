"""Durable, deduplicated service incident lifecycle operations."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import text

from app.core.reference_clock import db_now
from app.services.critical_evidence import (
    collect_critical_evidence,
    load_thresholds,
    utc_now,
)
from app.services.day1_readiness import (
    execution_readiness,
    reconciliation_vocabulary,
)
from app.services.feed_freshness import collect_feed_freshness, feed_class_summary
from app.services.rate_limit_priority import rate_limit_evidence
from app.services.signal_state import read_signal_states
from app.services.trader_watchlist_service import capacity_evidence

LOG = logging.getLogger("fomocopy.service_incidents")

UNRESOLVED_STATUSES = ("OPEN", "ACKNOWLEDGED", "REQUIRES_REVIEW")
# Incident severities, least severe first. HIGH blocks HEALTHY but does not
# degrade the foundation; CRITICAL degrades it.
SEVERITY_ORDER = ("INFO", "WARNING", "HIGH", "CRITICAL")
WATCHDOG_STALE_SECONDS = 30

# Global Health states, most severe first.
GLOBAL_HEALTH_STATES = (
    "SAFE_MODE",
    "REQUIRES_REVIEW",
    "DEGRADED",
    "WATCH",
    "HEALTHY",
)

# Raw position-worker states that mean monitoring deliberately stopped
# (the worker fails closed by writing FAILED; STOPPED is a clean shutdown).
SAFE_MODE_WORKER_STATES = frozenset({"FAILED", "STOPPED"})

# Producer-backed critical evidence (see app.services.critical_evidence).
# Each item is recomputed from persisted measurements on every read; while
# any of them is not VERIFIED, Global Health can never be HEALTHY.
PRODUCED_CRITICAL_EVIDENCE = ("source_state", "reconciliation", "clock", "asset_risk")


def _audit(
    connection,
    *,
    action: str,
    target: str,
    before: dict | None,
    after: dict,
) -> None:
    connection.execute(
        text("""
            INSERT INTO audit_events
                (actor_type, actor_id, action, target, before_state, after_state)
            VALUES
                ('service', 'position-worker-watchdog', :action, :target,
                 CAST(:before AS jsonb), CAST(:after AS jsonb))
        """),
        {
            "action": action,
            "target": target,
            "before": json.dumps(before) if before is not None else None,
            "after": json.dumps(after),
        },
    )


def open_or_observe_incident(
    connection,
    *,
    service: str,
    incident_type: str,
    severity: str,
    evidence: dict,
    observed_at: datetime | None = None,
) -> UUID:
    """Atomically create an incident or update its unresolved occurrence.

    A repeated occurrence with a higher severity escalates the unresolved
    incident (audited); severity is never lowered here.
    """
    if severity not in SEVERITY_ORDER:
        raise ValueError(f"Unsupported incident severity: {severity}")
    stamp = observed_at or db_now(connection)
    incident_key = f"{service}:{incident_type}"
    connection.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": incident_key},
    )
    row = connection.execute(
        text("""
            SELECT incident_id, lifecycle_status, occurrence_count, evidence,
                   severity
            FROM service_incidents
            WHERE incident_key = :key
              AND lifecycle_status IN ('OPEN','ACKNOWLEDGED','REQUIRES_REVIEW')
            FOR UPDATE
        """),
        {"key": incident_key},
    ).mappings().first()
    if row is not None:
        merged = row["evidence"] if isinstance(row["evidence"], dict) else {}
        merged.update(evidence)
        current = row["severity"]
        escalated = (
            current in SEVERITY_ORDER
            and SEVERITY_ORDER.index(severity) > SEVERITY_ORDER.index(current)
        )
        connection.execute(
            text("""
                UPDATE service_incidents
                SET last_observed_at = :stamp,
                    occurrence_count = :count,
                    evidence = CAST(:evidence AS jsonb),
                    severity = :severity,
                    updated_at = :stamp
                WHERE incident_id = :id
            """),
            {
                "stamp": stamp,
                "count": row["occurrence_count"] + 1,
                "evidence": json.dumps(merged, default=str),
                "severity": severity if escalated else current,
                "id": row["incident_id"],
            },
        )
        if escalated:
            _audit(
                connection,
                action="incident_escalated",
                target=str(row["incident_id"]),
                before={"severity": current},
                after={"severity": severity, "incident_key": incident_key},
            )
        return row["incident_id"]

    incident_id = uuid4()
    connection.execute(
        text("""
            INSERT INTO service_incidents
                (incident_id, incident_key, service, incident_type, severity,
                 lifecycle_status, first_detected_at, last_observed_at,
                 occurrence_count, evidence, created_at, updated_at)
            VALUES
                (:id, :key, :service, :type, :severity, 'OPEN', :stamp,
                 :stamp, 1, CAST(:evidence AS jsonb), :stamp, :stamp)
        """),
        {
            "id": incident_id,
            "key": incident_key,
            "service": service,
            "type": incident_type,
            "severity": severity,
            "stamp": stamp,
            "evidence": json.dumps(evidence, default=str),
        },
    )
    _audit(
        connection,
        action="incident_opened",
        target=str(incident_id),
        before=None,
        after={
            "incident_key": incident_key,
            "service": service,
            "incident_type": incident_type,
            "severity": severity,
            "lifecycle_status": "OPEN",
            "evidence": evidence,
        },
    )
    return incident_id


def resolve_verified_incidents(
    connection,
    *,
    service: str,
    evidence: dict,
    resolved_at: datetime | None = None,
) -> int:
    """Resolve open/acknowledged incidents only on positive recovery evidence."""
    stamp = resolved_at or db_now(connection)
    rows = connection.execute(
        text("""
            SELECT incident_id, incident_key, lifecycle_status, evidence
            FROM service_incidents
            WHERE service = :service
              AND lifecycle_status IN ('OPEN','ACKNOWLEDGED')
            FOR UPDATE
        """),
        {"service": service},
    ).mappings().all()
    for row in rows:
        prior = row["evidence"] if isinstance(row["evidence"], dict) else {}
        resolved_evidence = {**prior, "recovery": evidence}
        connection.execute(
            text("""
                UPDATE service_incidents
                SET lifecycle_status = 'RESOLVED', resolved_at = :stamp,
                    last_observed_at = :stamp,
                    evidence = CAST(:evidence AS jsonb), updated_at = :stamp
                WHERE incident_id = :id
            """),
            {
                "stamp": stamp,
                "evidence": json.dumps(resolved_evidence),
                "id": row["incident_id"],
            },
        )
        _audit(
            connection,
            action="incident_resolved",
            target=str(row["incident_id"]),
            before={"lifecycle_status": row["lifecycle_status"], "evidence": prior},
            after={"lifecycle_status": "RESOLVED", "recovery": evidence},
        )
    return len(rows)


def resolve_incident_by_key(
    connection,
    *,
    incident_key: str,
    evidence: dict,
    resolved_at: datetime | None = None,
) -> int:
    """Resolve one incident identity on positive recovery evidence.

    Targeted by key so that one producer's recovery never resolves another
    producer's incident. REQUIRES_REVIEW incidents are never auto-resolved.
    """
    stamp = resolved_at or db_now(connection)
    rows = connection.execute(
        text("""
            SELECT incident_id, lifecycle_status, evidence
            FROM service_incidents
            WHERE incident_key = :key
              AND lifecycle_status IN ('OPEN','ACKNOWLEDGED')
            FOR UPDATE
        """),
        {"key": incident_key},
    ).mappings().all()
    for row in rows:
        prior = row["evidence"] if isinstance(row["evidence"], dict) else {}
        connection.execute(
            text("""
                UPDATE service_incidents
                SET lifecycle_status = 'RESOLVED', resolved_at = :stamp,
                    last_observed_at = :stamp,
                    evidence = CAST(:evidence AS jsonb), updated_at = :stamp
                WHERE incident_id = :id
            """),
            {
                "stamp": stamp,
                "evidence": json.dumps({**prior, "recovery": evidence}, default=str),
                "id": row["incident_id"],
            },
        )
        _audit(
            connection,
            action="incident_resolved",
            target=str(row["incident_id"]),
            before={"lifecycle_status": row["lifecycle_status"]},
            after={"lifecycle_status": "RESOLVED", "recovery": evidence},
        )
    return len(rows)


def transition_incident(
    engine,
    incident_id: UUID,
    lifecycle_status: str,
    *,
    actor_id: str,
) -> dict:
    """Acknowledge an incident or explicitly flag it for review."""
    if lifecycle_status not in {"ACKNOWLEDGED", "REQUIRES_REVIEW"}:
        raise ValueError("Unsupported manual incident lifecycle transition")
    with engine.begin() as connection:
        row = connection.execute(
            text("""
                SELECT incident_id, lifecycle_status, evidence
                FROM service_incidents WHERE incident_id = :id FOR UPDATE
            """),
            {"id": incident_id},
        ).mappings().first()
        if row is None:
            raise LookupError("Incident not found")
        if row["lifecycle_status"] not in {
            "OPEN", "ACKNOWLEDGED", "REQUIRES_REVIEW"
        }:
            raise ValueError("Resolved incidents cannot be transitioned")
        old = row["lifecycle_status"]
        if old != lifecycle_status:
            connection.execute(
                text("""
                    UPDATE service_incidents SET lifecycle_status = :state,
                        updated_at = now() WHERE incident_id = :id
                """),
                {"state": lifecycle_status, "id": incident_id},
            )
            _audit(
                connection,
                action=(
                    "incident_acknowledged"
                    if lifecycle_status == "ACKNOWLEDGED"
                    else "incident_requires_review"
                ),
                target=str(incident_id),
                before={"lifecycle_status": old},
                after={"lifecycle_status": lifecycle_status, "actor_id": actor_id},
            )
        return {"incident_id": str(incident_id), "lifecycle_status": lifecycle_status}


def record_global_health_change(connection, state: str, evidence: dict) -> None:
    """Audit only actual Global Health state transitions."""
    previous = connection.execute(
        text("""
            SELECT after_state FROM audit_events
            WHERE action = 'global_health_changed'
            ORDER BY occurred_at DESC, id DESC LIMIT 1
        """)
    ).scalar_one_or_none()
    previous_state = previous.get("state") if isinstance(previous, dict) else None
    if previous_state == state:
        return
    _audit(
        connection,
        action="global_health_changed",
        target="global",
        before={"state": previous_state},
        after={"state": state, "evidence": evidence},
    )


def _asset_risk_gate_summary(connection, now) -> dict:
    from app.services.asset_risk_gate import gate_summary

    try:
        with connection.begin_nested():
            return {**gate_summary(connection, now=now),
                    "basis": "PER_ASSET_SEPARATE_FROM_GLOBAL_HEALTH"}
    except Exception as exc:
        LOG.warning("Asset risk gate summary unavailable: %s", type(exc).__name__)
        return {"status": "UNAVAILABLE", "execution": "DISABLED"}


def _certification_integrity(connection) -> dict:
    """Re-verify the signed certification hash chain (fail closed)."""
    from app.services.asset_risk_reviewers import verify_certification_chain

    try:
        with connection.begin_nested():
            return verify_certification_chain(connection)
    except Exception as exc:
        LOG.warning("Certification integrity check unavailable: %s",
                    type(exc).__name__)
        return {"status": "UNVERIFIED", "error": type(exc).__name__}


def global_health_evidence(
    connection,
    *,
    feed_status: str | None = None,
    now: datetime | None = None,
    thresholds=None,
) -> dict:
    """Compute false-green-safe Global Health.

    HEALTHY requires EVERY critical evidence item to be VERIFIED: position
    worker (fresh heartbeat + authoritative lock), watchdog, market feed,
    source state, reconciliation, clock and asset risk. Any UNVERIFIED,
    NOT_AVAILABLE, STALE or DEGRADED item prevents HEALTHY.

    feed_status is the caller's market-feed evidence ("VERIFIED" only when
    the feed is proven connected and fresh); omitted means UNVERIFIED.

    States, most severe first:
    - SAFE_MODE: the position worker has stopped/failed closed, or the
      measured clock offset is beyond the critical threshold.
    - REQUIRES_REVIEW: stored data or incidents need a human (an incident
      flagged REQUIRES_REVIEW, an unresolved reconciliation mismatch,
      watchlist capacity/ownership violations, an asset marked RISK_NORMAL
      without complete coverage, or a LIVE_AUTHORIZED asset without
      verified risk).
    - DEGRADED: foundation evidence failed (stale heartbeat, lock missing,
      watchdog not connected, unresolved critical incident).
    - WATCH: foundation is good but some critical evidence is unverified.
    - HEALTHY: all critical evidence verified.

    Every age is measured against ONE clock: the PostgreSQL reference clock
    (clock_timestamp()), which also stamped the rows being aged. A negative
    age (a row from the future) is still rejected, fail closed.
    """
    if now is None:
        now = db_now(connection)
    worker = connection.execute(
        text("""
            SELECT state, heartbeat_at, metadata FROM worker_registry
            WHERE id = 'position-monitor-primary' AND role = 'position_monitor'
        """)
    ).mappings().first()
    heartbeat_age = None
    lock_held = False
    raw_worker_state = None
    if worker is None:
        worker_state = "FAILED"
    else:
        raw_worker_state = worker["state"]
        heartbeat = worker["heartbeat_at"]
        if heartbeat is not None and heartbeat.tzinfo is None:
            heartbeat = heartbeat.replace(tzinfo=UTC)
        heartbeat_age = (
            (now - heartbeat).total_seconds() if heartbeat else None
        )
        metadata = worker["metadata"] if isinstance(worker["metadata"], dict) else {}
        pid = metadata.get("lock_backend_pid")
        if isinstance(pid, int) and not isinstance(pid, bool):
            lock_held = bool(connection.execute(
                text("""
                    SELECT EXISTS (
                        SELECT 1 FROM pg_locks
                        WHERE locktype = 'advisory' AND granted AND pid = :pid
                          AND CAST(classid AS bigint) = (
                              (CAST(:key AS bigint) >> 32) & 4294967295
                          )
                          AND CAST(objid AS bigint) = (
                              CAST(:key AS bigint) & 4294967295
                          )
                          AND objsubid = 1
                    )
                """), {"pid": pid, "key": 74021002}
            ).scalar_one())
        worker_state = worker["state"]
        if heartbeat_age is None or heartbeat_age < 0 or heartbeat_age > 20:
            worker_state = "DEGRADED"
        elif worker_state == "ACTIVE" and not lock_held:
            worker_state = "DEGRADED"

    watchdog = connection.execute(
        text("""
            SELECT state, checked_at FROM service_health
            WHERE service = 'position_worker'
            ORDER BY checked_at DESC, id DESC LIMIT 1
        """)
    ).mappings().first()
    watchdog_age = None
    watchdog_status = "UNVERIFIED"
    if watchdog is not None:
        checked_at = watchdog["checked_at"]
        if checked_at.tzinfo is None:
            checked_at = checked_at.replace(tzinfo=UTC)
        watchdog_age = (now - checked_at).total_seconds()
        if 0 <= watchdog_age <= WATCHDOG_STALE_SECONDS:
            watchdog_status = (
                "CONNECTED" if watchdog["state"] == "CONNECTED" else "DEGRADED"
            )
        else:
            watchdog_status = "STALE"

    critical_count = connection.execute(
        text("""
            SELECT count(*) FROM service_incidents
            WHERE severity = 'CRITICAL'
              AND lifecycle_status IN ('OPEN','ACKNOWLEDGED','REQUIRES_REVIEW')
        """)
    ).scalar_one()
    high_count = connection.execute(
        text("""
            SELECT count(*) FROM service_incidents
            WHERE severity = 'HIGH'
              AND lifecycle_status IN ('OPEN','ACKNOWLEDGED','REQUIRES_REVIEW')
        """)
    ).scalar_one()
    review_count = connection.execute(
        text("""
            SELECT count(*) FROM service_incidents
            WHERE lifecycle_status = 'REQUIRES_REVIEW'
        """)
    ).scalar_one()

    # Assets marked RISK_NORMAL without a reviewed critical-coverage
    # certification (for example rows promoted by the former INFO ->
    # RISK_NORMAL defect). A critical integrity incident, not asset coverage.
    unverified_normal_assets = connection.execute(
        text("""
            SELECT count(*) FROM asset_registry a
            WHERE a.risk_state = 'RISK_NORMAL'
              AND NOT EXISTS (
                  SELECT 1 FROM asset_risk_certifications c
                  WHERE c.asset_registry_id = a.id
                    AND c.decision = 'CERTIFY_RISK_NORMAL'
                    AND COALESCE(a.risk_coverage ->> 'status', '')
                        = 'CRITICAL_COVERAGE_VERIFIED'
                    AND c.id = CAST(NULLIF(
                        a.risk_coverage ->> 'certification_record_id', '')
                        AS bigint))
        """)
    ).scalar_one()

    # LIVE_AUTHORIZED is never set automatically; any such asset without
    # certified RISK_NORMAL complete coverage needs a human.
    live_without_verified_risk = connection.execute(
        text("""
            SELECT count(*) FROM asset_registry a
            WHERE a.authorization_state = 'LIVE_AUTHORIZED'
              AND NOT (
                  a.risk_state = 'RISK_NORMAL'
                  AND COALESCE(a.risk_coverage ->> 'status', '')
                      = 'CRITICAL_COVERAGE_VERIFIED'
                  AND EXISTS (
                      SELECT 1 FROM asset_risk_certifications c
                      WHERE c.asset_registry_id = a.id
                        AND c.decision = 'CERTIFY_RISK_NORMAL'
                        AND c.id = CAST(NULLIF(
                            a.risk_coverage ->> 'certification_record_id', '')
                            AS bigint))
              )
        """)
    ).scalar_one()

    capacity = capacity_evidence(connection)
    asset_gate = _asset_risk_gate_summary(connection, now)
    certification_integrity = _certification_integrity(connection)
    integrity_failed = certification_integrity.get("status") != "VERIFIED"
    produced = collect_critical_evidence(
        connection, now=now, thresholds=thresholds
    )
    day1 = _day1_reliability_evidence(connection, now=now, thresholds=thresholds)
    signals_not_live = sorted(
        feed_class
        for feed_class, value in day1["signal_states"].items()
        if not value.get("all_live_or_recovered")
    )
    reconciliation_mismatch = produced["reconciliation"]["status"] == "MISMATCH"
    clock_critical = produced["clock"]["status"] == "CRITICAL"

    foundation_healthy = (
        worker_state == "ACTIVE"
        and lock_held
        and watchdog_status == "CONNECTED"
        and critical_count == 0
    )

    critical_evidence = {
        "position_worker": (
            "VERIFIED" if worker_state == "ACTIVE" and lock_held
            else worker_state if worker_state != "ACTIVE"
            else "LOCK_NOT_HELD"
        ),
        "watchdog": (
            "VERIFIED" if watchdog_status == "CONNECTED" else watchdog_status
        ),
        # Socket-level evidence from the caller AND per-feed freshness.
        "market_feed": (
            produced["market_feeds"]["status"]
            if feed_status == "VERIFIED"
            else feed_status or "UNVERIFIED"
        ),
        **{name: produced[name]["status"] for name in PRODUCED_CRITICAL_EVIDENCE},
    }
    unverified = sorted(
        name for name, value in critical_evidence.items() if value != "VERIFIED"
    )

    reasons: list[str] = []
    if worker is None:
        reasons.append("position_worker_evidence_missing")
    elif raw_worker_state in SAFE_MODE_WORKER_STATES:
        reasons.append("position_worker_stopped")
    if review_count:
        reasons.append("incident_requires_review")
    if capacity["integrity"] != "CONSISTENT":
        reasons.append("watchlist_capacity_integrity")
    if unverified_normal_assets:
        reasons.append("asset_risk_normal_without_coverage")
    if live_without_verified_risk:
        reasons.append("asset_live_authorized_without_verified_risk")
    if integrity_failed:
        reasons.append("asset_risk_certification_integrity")
    if reconciliation_mismatch:
        reasons.append("reconciliation_mismatch")
    if clock_critical:
        reasons.append("clock_offset_critical")
    if high_count:
        reasons.append("unresolved_high_incidents")
    if not foundation_healthy:
        reasons.append("foundation_degraded")
    reasons.extend(f"unverified:{name}" for name in unverified)
    # An open socket or a single fresh value is not enough: every signal
    # must be LIVE (or RECOVERED after verified reconciliation).
    reasons.extend(f"signal_not_live:{name}" for name in signals_not_live)

    if raw_worker_state in SAFE_MODE_WORKER_STATES or clock_critical:
        state = "SAFE_MODE"
    elif (
        review_count
        or capacity["integrity"] != "CONSISTENT"
        or unverified_normal_assets
        or live_without_verified_risk
        or integrity_failed
        or reconciliation_mismatch
    ):
        state = "REQUIRES_REVIEW"
    elif not foundation_healthy:
        state = "DEGRADED"
    elif unverified or high_count or signals_not_live:
        state = "WATCH"
    else:
        state = "HEALTHY"

    evidence = {
        "state": state,
        "foundation_state": "HEALTHY" if foundation_healthy else "DEGRADED",
        "position_worker_state": worker_state,
        "heartbeat_age_seconds": heartbeat_age,
        "authoritative_lock_held": lock_held,
        "watchdog_status": watchdog_status,
        "watchdog_age_seconds": watchdog_age,
        "unresolved_critical_incidents": critical_count,
        "unresolved_high_incidents": high_count,
        "incidents_requiring_review": review_count,
        "database_status": "CONNECTED",
        "critical_evidence": critical_evidence,
        "critical_evidence_detail": produced,
        "unverified_critical_evidence": unverified,
        # New copy risk is blocked unless every critical item is verified.
        # Risk-reducing lifecycle handling is never blocked by this gate.
        # Execution remains disabled regardless.
        "new_risk_gate": "OPEN_EVIDENCE_ONLY" if state == "HEALTHY" else "BLOCKED",
        "execution": "DISABLED",
        "watchlist_capacity": capacity,
        "assets_normal_without_coverage": unverified_normal_assets,
        "assets_live_authorized_without_verified_risk": live_without_verified_risk,
        # Per-asset gate, reported separately: never part of the HEALTHY
        # decision and never implied by it.
        "asset_risk_gate": asset_gate,
        "asset_risk_certification_integrity": certification_integrity,
        "reasons": reasons,
        "feed_freshness": day1["feed_freshness"],
        "feed_class_status": day1["feed_class_status"],
        "signal_states": day1["signal_states"],
        "reconciliation_vocabulary": day1["reconciliation"],
        "reconciliation_state": day1["reconciliation"].get("state"),
        "rate_limit": day1["rate_limit"],
    }
    readiness = execution_readiness(
        global_state=state,
        database_available=True,
        critical=critical_evidence,
        feed_freshness=day1["feed_freshness"],
        signal_states=day1["signal_states"],
        reconciliation=day1["reconciliation"],
        rate_limit=day1["rate_limit"],
    )
    evidence["execution_readiness_state"] = readiness["state"]
    evidence["execution_readiness_detail"] = readiness
    record_global_health_change(
        connection,
        state,
        {k: v for k, v in evidence.items() if k not in _UNAUDITED_EVIDENCE},
    )
    return evidence


# Large, frequently changing detail kept out of the health-change audit row.
_UNAUDITED_EVIDENCE = frozenset({
    "feed_freshness", "signal_states", "reconciliation_vocabulary",
    "rate_limit", "execution_readiness_detail",
})


def _day1_reliability_evidence(connection, *, now=None, thresholds=None) -> dict:
    """Feed-class freshness, signal states, reconciliation vocabulary and
    rate-limit evidence. Every part fails closed independently."""
    current = now or utc_now()
    thresholds = thresholds or load_thresholds()
    freshness = collect_feed_freshness(
        connection, now=current, thresholds=thresholds
    )
    signals = read_signal_states(connection, now=current, thresholds=thresholds)
    wallet_signals = {
        suffix: value["state"]
        for suffix, value in (
            signals.get("SOURCE_USER_FEED", {}).get("subjects") or {}
        ).items()
    }
    try:
        with connection.begin_nested():
            reconciliation = reconciliation_vocabulary(
                connection, now=current, thresholds=thresholds,
                signal_subject_states=wallet_signals,
            )
    except Exception:
        reconciliation = {"state": "RECONCILING", "wallets": {},
                          "reason": "reconciliation_read_failed"}
    return {
        "feed_freshness": freshness,
        "feed_class_status": feed_class_summary(freshness),
        "signal_states": signals,
        "reconciliation": reconciliation,
        "rate_limit": rate_limit_evidence(connection, now=current),
    }
