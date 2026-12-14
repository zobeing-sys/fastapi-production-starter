"""
FomoCopy V1 - Backend clock-health evidence producer.

Measures the offset of FomoCopy's REFERENCE clock (PostgreSQL
clock_timestamp(), see app.core.reference_clock) against Hyperliquid's
server time (the `time` field of a public /info clearinghouseState response)
with NTP-style round-trip compensation. The sample with the smallest round
trip wins; its half round trip is the measurement uncertainty.

The reference clock is what every internal distributed timestamp uses, so
it is the clock that decides SAFE_MODE. The measuring container's own wall
clock is reduced to the reference through its measured offset to
PostgreSQL (both uncertainties are added); that local offset stays
observable as a WARNING incident (LOCAL_CLOCK_DRIFT) and never by itself
blocks or greens health.

Clock evidence is VERIFIED only from a successful measurement within the
warning threshold. A failed measurement is recorded as UNAVAILABLE (never
VERIFIED) and the previous success time is preserved for diagnostics.

Public read-only request. NO SIGNING. NO TRADING.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from datetime import UTC, datetime

from sqlalchemy import text

from app.core.reference_clock import (
    REFERENCE,
    calibrate,
    classify_local_drift,
    db_now,
)
from app.services.critical_evidence import (
    EvidenceThresholds,
    load_thresholds,
)
from app.services.hyperliquid_account_state import (
    post_info_request,
    validate_source_time,
)

LOG = logging.getLogger("fomocopy.clock_health")
PRODUCER = "position-monitor-primary"
SOURCE = "hyperliquid_info_time"
# Public, empty account: its clearinghouseState carries server time only.
PROBE_ADDRESS = "0x" + "0" * 40
SAMPLES = 3


class ClockMeasurementUnavailable(RuntimeError):
    """No trustworthy clock measurement could be taken."""


def read_hyperliquid_time_ms() -> int:
    payload = post_info_request(
        {"type": "clearinghouseState", "user": PROBE_ADDRESS}
    )
    if not isinstance(payload, dict):
        raise ClockMeasurementUnavailable("Invalid Hyperliquid time response")
    try:
        value = validate_source_time(payload)
    except ValueError as exc:
        raise ClockMeasurementUnavailable(str(exc)) from exc
    if value is None:
        raise ClockMeasurementUnavailable("Hyperliquid response has no time")
    return value


def measure_clock_offset(
    *,
    time_reader: Callable[[], int] = read_hyperliquid_time_ms,
    samples: int = SAMPLES,
    max_rtt_ms: int,
    wall_clock: Callable[[], float] = time.time,
    monotonic: Callable[[], float] = time.monotonic,
) -> dict:
    """Return offset_ms = server_time - local_time (positive: local is behind)."""
    measurements = []
    errors = []
    for _ in range(samples):
        started_wall = wall_clock()
        started = monotonic()
        try:
            server_ms = time_reader()
        except Exception as exc:
            errors.append(type(exc).__name__)
            continue
        rtt_ms = max(0.0, (monotonic() - started) * 1000)
        if isinstance(server_ms, bool) or not isinstance(server_ms, int):
            errors.append("invalid_server_time")
            continue
        if rtt_ms > max_rtt_ms:
            errors.append("round_trip_too_slow")
            continue
        local_mid_ms = started_wall * 1000 + rtt_ms / 2
        measurements.append({
            "offset_ms": round(server_ms - local_mid_ms, 1),
            "rtt_ms": round(rtt_ms, 1),
        })
    if not measurements:
        raise ClockMeasurementUnavailable(
            "No valid clock sample: " + ",".join(errors or ["no_samples"])
        )
    best = min(measurements, key=lambda item: item["rtt_ms"])
    return {
        "source": SOURCE,
        "offset_ms": best["offset_ms"],
        # Half round trip plus 1 ms server-time resolution.
        "uncertainty_ms": round(best["rtt_ms"] / 2 + 1, 1),
        "rtt_ms": best["rtt_ms"],
        "samples": len(measurements),
        "failed_samples": len(errors),
    }


def classify_clock(measurement: dict, thresholds: EvidenceThresholds) -> str:
    offset = abs(float(measurement["offset_ms"]))
    uncertainty = float(measurement["uncertainty_ms"])
    if offset - uncertainty >= thresholds.clock_critical_ms:
        return "CRITICAL"  # certainly beyond critical
    if offset + uncertainty <= thresholds.clock_warning_ms:
        return "VERIFIED"  # certainly within tolerance
    return "WARNING"


def record_clock_check(
    connection,
    *,
    status: str,
    measurement: dict,
    checked_at: datetime,
) -> None:
    previous = connection.execute(
        text("""
            SELECT status FROM critical_evidence_checks
            WHERE evidence_key = 'clock' FOR UPDATE
        """)
    ).scalar_one_or_none()
    succeeded = status != "UNAVAILABLE"
    connection.execute(
        text("""
            INSERT INTO critical_evidence_checks
                (evidence_key, status, producer, checked_at, last_success_at,
                 measurement, updated_at)
            VALUES ('clock', :status, :producer, :stamp,
                    CASE WHEN CAST(:succeeded AS boolean)
                         THEN CAST(:stamp AS timestamptz) END,
                    CAST(:measurement AS jsonb), :stamp)
            ON CONFLICT (evidence_key) DO UPDATE SET
                status = EXCLUDED.status,
                producer = EXCLUDED.producer,
                checked_at = EXCLUDED.checked_at,
                last_success_at = COALESCE(
                    EXCLUDED.last_success_at,
                    critical_evidence_checks.last_success_at),
                measurement = EXCLUDED.measurement,
                updated_at = EXCLUDED.updated_at
        """),
        {
            "status": status,
            "producer": PRODUCER,
            "stamp": checked_at,
            "succeeded": succeeded,
            "measurement": json.dumps(measurement),
        },
    )
    if previous != status:
        connection.execute(
            text("""
                INSERT INTO audit_events
                    (actor_type, actor_id, action, target, before_state,
                     after_state)
                VALUES ('service', :producer, 'clock_health_changed', 'clock',
                        CAST(:before AS jsonb), CAST(:after AS jsonb))
            """),
            {
                "producer": PRODUCER,
                "before": json.dumps({"status": previous}),
                "after": json.dumps({"status": status, "measurement": measurement}),
            },
        )


CLOCK_INCIDENT_SERVICE = "backend"
# status -> (incident type, severity) opened while that status persists.
CLOCK_INCIDENTS = {
    "WARNING": ("CLOCK_SKEW_WARNING", "HIGH"),
    "CRITICAL": ("CLOCK_SKEW_CRITICAL", "CRITICAL"),
    "UNAVAILABLE": ("CLOCK_SOURCE_UNAVAILABLE", "WARNING"),
}


def sync_clock_incidents(
    connection, status: str, measurement: dict, checked_at: datetime
) -> None:
    """Open the incident for the current clock status; resolve the others.

    Only incidents disproved by this measurement are resolved: a WARNING
    proves the offset is below critical, and any measurement proves the
    source is reachable. VERIFIED resolves all clock incidents.
    """
    from app.services.service_incidents import (
        open_or_observe_incident,
        resolve_incident_by_key,
    )

    current = CLOCK_INCIDENTS.get(status)
    if current is not None:
        incident_type, severity = current
        open_or_observe_incident(
            connection,
            service=CLOCK_INCIDENT_SERVICE,
            incident_type=incident_type,
            severity=severity,
            evidence={"clock_status": status, **measurement},
            observed_at=checked_at,
        )
    if status == "UNAVAILABLE":
        return
    for other_status, (incident_type, _severity) in CLOCK_INCIDENTS.items():
        if other_status == status:
            continue
        if status == "CRITICAL" and other_status == "WARNING":
            continue  # still at least a warning
        resolve_incident_by_key(
            connection,
            incident_key=f"{CLOCK_INCIDENT_SERVICE}:{incident_type}",
            evidence={"clock_status": status,
                      "offset_ms": measurement.get("offset_ms")},
            resolved_at=checked_at,
        )


def reference_offset(local_measurement: dict, local_clock: dict) -> dict:
    """Reduce a local-clock measurement to the PostgreSQL reference clock.

    hyperliquid - reference = (hyperliquid - local) + (local - reference);
    the two uncertainties add up. The local offset is kept for diagnosis.
    """
    local_offset = float(local_measurement["offset_ms"])
    local_minus_reference = float(local_clock["local_minus_reference_ms"])
    return {
        **local_measurement,
        "reference": REFERENCE,
        "offset_ms": round(local_offset + local_minus_reference, 1),
        "uncertainty_ms": round(
            float(local_measurement["uncertainty_ms"])
            + float(local_clock["uncertainty_ms"]), 1),
        "local_offset_ms": local_offset,
        "local_uncertainty_ms": float(local_measurement["uncertainty_ms"]),
        "local_minus_reference_ms": local_minus_reference,
        "reference_uncertainty_ms": float(local_clock["uncertainty_ms"]),
    }


def run_clock_check(
    engine,
    *,
    thresholds: EvidenceThresholds | None = None,
    measure: Callable[..., dict] = measure_clock_offset,
    now: Callable[[], datetime] | None = None,
) -> dict:
    """Take one measurement and persist it. Never raises on source failure.

    The classified offset is the REFERENCE clock's (PostgreSQL); without a
    fresh reference calibration the check is UNAVAILABLE, never VERIFIED.
    """
    thresholds = thresholds or load_thresholds()
    try:
        local_measurement = measure(max_rtt_ms=thresholds.clock_max_rtt_ms)
        # Calibrate right after the Hyperliquid samples so both offsets
        # describe the same moment of this container's clock.
        local_clock = calibrate(engine)
        if local_clock.get("status") != "CALIBRATED":
            raise ClockMeasurementUnavailable("reference clock not calibrated")
        measurement = reference_offset(local_measurement, local_clock)
        status = classify_clock(measurement, thresholds)
    except Exception as exc:
        measurement = {
            "source": SOURCE,
            "error": f"{type(exc).__name__}: {exc}"[:300],
        }
        status = "UNAVAILABLE"
        LOG.warning("Clock measurement unavailable: %s", type(exc).__name__)
    measurement["warning_ms"] = thresholds.clock_warning_ms
    measurement["critical_ms"] = thresholds.clock_critical_ms
    with engine.begin() as connection:
        stamp = (now() if now is not None else db_now(connection)).astimezone(UTC)
        record_clock_check(
            connection, status=status, measurement=measurement, checked_at=stamp
        )
        sync_clock_incidents(connection, status, measurement, stamp)
    return {"status": status, **measurement, "checked_at": stamp.isoformat()}


# Local wall-clock drift of one process against the reference clock.
# Observability only: WARNING severity never blocks or greens Global Health
# (the reference clock check above decides SAFE_MODE).
LOCAL_DRIFT_INCIDENT_PREFIX = "LOCAL_CLOCK_DRIFT"
LOCAL_DRIFT_SEVERITY = "WARNING"
LOCAL_DRIFT_SYNC_SECONDS = 60.0
_LOCAL_DRIFT_STATE: dict[str, tuple[str, float]] = {}


def local_drift_incident_type(producer: str) -> str:
    """One incident identity per process, under the existing 'backend' service
    (service_incidents.service references system_connections)."""
    return (
        f"{LOCAL_DRIFT_INCIDENT_PREFIX}_"
        + "".join(c if c.isalnum() else "_" for c in producer).upper()
    )


def sync_local_clock_drift(
    connection,
    *,
    producer: str,
    evidence: dict,
    stamp: datetime,
    thresholds: EvidenceThresholds | None = None,
    force: bool = False,
    monotonic: Callable[[], float] = time.monotonic,
) -> str:
    """Open/observe or resolve this producer's LOCAL_CLOCK_DRIFT incident.

    DRIFT (certainly beyond the warning threshold) opens or observes the
    incident; OK (certainly within it) resolves it; UNCERTAIN and
    UNCALIBRATED change nothing. Writes are throttled per producer to one
    every LOCAL_DRIFT_SYNC_SECONDS unless the classification changes.
    """
    from app.services.service_incidents import (
        open_or_observe_incident,
        resolve_incident_by_key,
    )

    thresholds = thresholds or load_thresholds()
    status = classify_local_drift(evidence, thresholds.clock_warning_ms)
    previous = _LOCAL_DRIFT_STATE.get(producer)
    current = monotonic()
    if (
        not force
        and previous is not None
        and previous[0] == status
        and current - previous[1] < LOCAL_DRIFT_SYNC_SECONDS
    ):
        return status
    incident_type = local_drift_incident_type(producer)
    detail = {
        "producer": producer,
        "local_clock_status": status,
        "warning_ms": thresholds.clock_warning_ms,
        **evidence,
    }
    # Observability must never break the caller's transaction (a heartbeat
    # failure makes the position worker fail closed): isolate it in a
    # savepoint and retry on the next call if it fails.
    try:
        with connection.begin_nested():
            if status == "DRIFT":
                open_or_observe_incident(
                    connection,
                    service=CLOCK_INCIDENT_SERVICE,
                    incident_type=incident_type,
                    severity=LOCAL_DRIFT_SEVERITY,
                    evidence=detail,
                    observed_at=stamp,
                )
            elif status == "OK":
                resolve_incident_by_key(
                    connection,
                    incident_key=f"{CLOCK_INCIDENT_SERVICE}:{incident_type}",
                    evidence=detail,
                    resolved_at=stamp,
                )
    except Exception:
        LOG.exception("Local clock drift incident could not be synchronized")
        return status
    _LOCAL_DRIFT_STATE[producer] = (status, current)
    return status
