"""Day-2 alerts (Prompt 3 Section 62). SHADOW ONLY.

Every alert is one append-only occurrence in ``shadow_alerts`` with a unique
``dedup_key``: the same occurrence is stored once however often it is seen,
and the Shadow Lab groups occurrences by code (deduplicated incidents).

A CRITICAL alert also opens (or observes) a Day-1 service incident, so Global
Health stops new Shadow risk until an operator resolves it: a corrupted ledger
must never keep simulating new positions (Sections 61 and 78). Lower
severities never block anything by themselves.

Alerts carry identifiers, codes and amounts only, never credentials.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from sqlalchemy import text

from app.decision import reasons as R

CRITICAL, HIGH, WARNING, INFO = "CRITICAL", "HIGH", "WARNING", "INFO"
SEVERITIES = (CRITICAL, HIGH, WARNING, INFO)
# service_incidents.service references system_connections: Day-2 incidents use
# the existing 'backend' service, as Day-1 clock drift does, with a DAY2_ type.
INCIDENT_SERVICE = "backend"
INCIDENT_TYPE_PREFIX = "DAY2_"

# CRITICAL
SHADOW_LEDGER_CORRUPTION = "SHADOW_LEDGER_CORRUPTION"
ATTRIBUTION_MISMATCH_UNRESOLVED = "ATTRIBUTION_MISMATCH_UNRESOLVED"
DECISION_ENGINE_STATE_INCONSISTENCY = "DECISION_ENGINE_STATE_INCONSISTENCY"
CRITICAL_SOURCE_STATE_MISMATCH = "CRITICAL_SOURCE_STATE_MISMATCH"
# HIGH
SIGNAL_LOSS_DURING_PENDING_ENTRY = "SIGNAL_LOSS_DURING_PENDING_ENTRY"
SAFE_MODE = "SAFE_MODE"
RECONCILIATION_FAILURE = "RECONCILIATION_FAILURE"
ASSET_RISK_HIGH_WITH_EXPOSURE = "ASSET_RISK_HIGH_WITH_EXPOSURE"
# WARNING
TOO_LATE = "TOO_LATE"
UNIT_TOO_SMALL = "UNIT_TOO_SMALL"
RISK_BLOCKED = "RISK_BLOCKED"
CONCENTRATION_LIMIT = "CONCENTRATION_LIMIT"
RESERVE_PRESSURE = "RESERVE_PRESSURE"
COPY_QUALITY_REJECT = "COPY_QUALITY_REJECT"
ASSET_RISK_CAUTION = "ASSET_RISK_CAUTION"
RISK_COVERAGE_INCOMPLETE = "RISK_COVERAGE_INCOMPLETE"
# INFO
SHADOW_OPEN = "SHADOW_OPEN"
AUTO_FALLBACK_SIMULATED = "AUTO_FALLBACK_SIMULATED"
USER_OVERRIDE_SIMULATED = "USER_OVERRIDE_SIMULATED"
SHADOW_INCREASE = "SHADOW_INCREASE"
SHADOW_REDUCE = "SHADOW_REDUCE"
SHADOW_FULL_CLOSE = "SHADOW_FULL_CLOSE"

SEVERITY = {
    SHADOW_LEDGER_CORRUPTION: CRITICAL,
    ATTRIBUTION_MISMATCH_UNRESOLVED: CRITICAL,
    DECISION_ENGINE_STATE_INCONSISTENCY: CRITICAL,
    CRITICAL_SOURCE_STATE_MISMATCH: CRITICAL,
    SIGNAL_LOSS_DURING_PENDING_ENTRY: HIGH,
    SAFE_MODE: HIGH,
    RECONCILIATION_FAILURE: HIGH,
    ASSET_RISK_HIGH_WITH_EXPOSURE: HIGH,
    TOO_LATE: WARNING,
    UNIT_TOO_SMALL: WARNING,
    RISK_BLOCKED: WARNING,
    CONCENTRATION_LIMIT: WARNING,
    RESERVE_PRESSURE: WARNING,
    COPY_QUALITY_REJECT: WARNING,
    ASSET_RISK_CAUTION: WARNING,
    RISK_COVERAGE_INCOMPLETE: WARNING,
    SHADOW_OPEN: INFO,
    AUTO_FALLBACK_SIMULATED: INFO,
    USER_OVERRIDE_SIMULATED: INFO,
    SHADOW_INCREASE: INFO,
    SHADOW_REDUCE: INFO,
    SHADOW_FULL_CLOSE: INFO,
}

# Reconciliation codes (Section 51) to CRITICAL alerts.
MISMATCH_ALERT = {
    "SHADOW_POSITION_MISMATCH": SHADOW_LEDGER_CORRUPTION,
    "ATTRIBUTION_MISMATCH": ATTRIBUTION_MISMATCH_UNRESOLVED,
    "LIFECYCLE_MISMATCH": DECISION_ENGINE_STATE_INCONSISTENCY,
}
# Rejected decision codes (Section 53) to WARNING alerts.
REJECT_ALERT = {
    "TOO_LATE": TOO_LATE,
    "UNIT_TOO_SMALL": UNIT_TOO_SMALL,
    R.RISK_BLOCKED: RISK_BLOCKED,
    R.CONCENTRATION_LIMIT: CONCENTRATION_LIMIT,
    R.COPY_QUALITY_REJECT: COPY_QUALITY_REJECT,
    R.ASSET_RISK_CAUTION: ASSET_RISK_CAUTION,
    R.ASSET_RISK_UNKNOWN: RISK_COVERAGE_INCOMPLETE,
}
ACTION_ALERT = {
    "OPEN": SHADOW_OPEN,
    "INCREASE": SHADOW_INCREASE,
    "REDUCE": SHADOW_REDUCE,
    "FULL_CLOSE": SHADOW_FULL_CLOSE,
}
EXPOSURE_RISK_REJECTS = (R.ASSET_RISK_HIGH, R.ASSET_RISK_BLOCKED)


def raise_alert(connection, owner_id: str, code: str, dedup_key: str, *,
                subject: str | None = None, detail: dict[str, Any] | None = None,
                open_incident: bool = True) -> bool:
    """Store one occurrence; False when it was already stored (deduplicated)."""
    severity = SEVERITY[code]
    payload = {"owner_id": owner_id, **(detail or {})}
    stored = connection.execute(text("""
        INSERT INTO shadow_alerts
            (owner_id, alert_code, severity, dedup_key, subject, detail)
        VALUES (:owner, :code, :severity, :key, :subject, CAST(:detail AS jsonb))
        ON CONFLICT (dedup_key) DO NOTHING
        RETURNING alert_id
    """), {"owner": owner_id, "code": code, "severity": severity,
           "key": f"{code}:{dedup_key}", "subject": subject,
           "detail": json.dumps(payload, default=str)}).first() is not None
    if stored and severity == CRITICAL and open_incident:
        from app.services.service_incidents import open_or_observe_incident

        open_or_observe_incident(
            connection, service=INCIDENT_SERVICE,
            incident_type=INCIDENT_TYPE_PREFIX + code,
            severity=CRITICAL, evidence={**payload, "subject": subject},
        )
    return stored


def hour_key(owner_id: str, now: datetime) -> str:
    return f"{owner_id}:{now.strftime('%Y-%m-%dT%H')}"


def decision_alerts(connection, owner_id: str, intent_id, *, outcome: str,
                    reason: str | None, asset: str) -> None:
    """WARNING for selected reject codes; HIGH when the asset's risk turned
    HIGH or BLOCKED while a Shadow position on it is still open."""
    if outcome != "REJECTED" or reason is None:
        return
    subject = f"execution_intent:{intent_id}"
    code = REJECT_ALERT.get(reason)
    if code is not None:
        raise_alert(connection, owner_id, code, str(intent_id), subject=subject,
                    detail={"asset": asset, "reject_reason_code": reason})
    if reason in EXPOSURE_RISK_REJECTS and connection.execute(text("""
        SELECT EXISTS (
            SELECT 1 FROM shadow_positions p
            WHERE p.owner_id = :owner AND p.asset = :asset AND NOT EXISTS (
                SELECT 1 FROM shadow_position_events e
                WHERE e.position_id = p.position_id
                  AND e.status IN ('CLOSED_CONFIRMED', 'EXIT_FAILED_CRITICAL')))
    """), {"owner": owner_id, "asset": asset}).scalar_one():
        raise_alert(connection, owner_id, ASSET_RISK_HIGH_WITH_EXPOSURE,
                    str(intent_id), subject=subject,
                    detail={"asset": asset, "reject_reason_code": reason})


def health_alert(connection, owner_id: str, state: str | None, now: datetime) -> None:
    """Once per owner and hour while new Shadow risk is held by health.

    REQUIRES_REVIEW comes from a Day-1 incident already, so no second
    incident is opened for it.
    """
    if state == "SAFE_MODE":
        raise_alert(connection, owner_id, SAFE_MODE, hour_key(owner_id, now),
                    detail={"global_health": state})
    elif state == "REQUIRES_REVIEW":
        raise_alert(connection, owner_id, CRITICAL_SOURCE_STATE_MISMATCH,
                    hour_key(owner_id, now), detail={"global_health": state},
                    open_incident=False)


# --------------------------------------------------------------------------
# Read side (Shadow Lab)
# --------------------------------------------------------------------------


def alert_summary(connection, owner_id: str, since: datetime,
                  limit: int = 20) -> dict[str, Any]:
    """Occurrences since ``since`` grouped by code, most severe and recent first."""
    rows = connection.execute(text("""
        SELECT alert_code, severity, count(*) AS occurrences,
               min(created_at) AS first_at, max(created_at) AS last_at,
               (array_agg(subject ORDER BY sequence DESC))[1] AS latest_subject
        FROM shadow_alerts
        WHERE owner_id = :owner AND created_at >= :since
        GROUP BY alert_code, severity
    """), {"owner": owner_id, "since": since}).all()
    order = {severity: index for index, severity in enumerate(SEVERITIES)}
    rows = sorted(rows, key=lambda r: (order[r.severity], -r.last_at.timestamp()))
    counts = {severity.lower(): 0 for severity in SEVERITIES}
    for row in rows:
        counts[row.severity.lower()] += row.occurrences
    return {"counts": counts, "items": [row._asdict() for row in rows[:limit]]}
