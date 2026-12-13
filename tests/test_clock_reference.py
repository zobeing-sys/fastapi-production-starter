"""PostgreSQL as the authoritative clock for internal distributed timestamps.

Reproduces the production finding of 2026-12-12: worker containers ran
1.5-3 s ahead of the API and PostgreSQL, so heartbeats and watchdog checks
written with the worker's wall clock looked like they came from the future
and fail-closed readers reported a healthy watchdog as STALE.

Each process clock skew below is simulated with a ReferenceClock whose wall
clock is shifted; PostgreSQL is the real test database.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from app.core import reference_clock
from app.core.reference_clock import ReferenceClock, classify_local_drift
from app.db.session import create_engine_from_settings
from app.services import clock_health
from app.services.critical_evidence import EvidenceThresholds
from app.services.service_incidents import global_health_evidence
from app.workers import position_monitor_worker as worker
from app.workers import position_worker_watchdog as watchdog
from tests.evidence_helpers import (
    neutralize_shared_state,
    seed_all_verified,
    seed_verified_foundation,
)

LOCK_KEY = worker.LOCK_KEY
SKEW_SECONDS = 3.0


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def engine(migrated_postgres):
    engine = create_engine_from_settings(migrated_postgres)
    yield engine
    engine.dispose()


@pytest.fixture
def lock_pid(engine):
    holder = engine.connect()
    try:
        pid = holder.execute(text("SELECT pg_backend_pid()")).scalar_one()
        acquired = holder.execute(
            text("SELECT pg_try_advisory_lock(:key)"), {"key": LOCK_KEY}
        ).scalar_one()
        holder.commit()
        if not acquired:
            pytest.skip("authoritative lock held by another process")
        yield pid
    finally:
        holder.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": LOCK_KEY})
        holder.commit()
        holder.close()


def use_process_clock(monkeypatch, skew_seconds: float) -> ReferenceClock:
    """Simulate this process's container wall clock running skew_seconds ahead."""
    clock = ReferenceClock(wall_clock=lambda: time.time() + skew_seconds)
    monkeypatch.setattr(reference_clock, "REFERENCE_CLOCK", clock)
    return clock


@pytest.fixture
def clean_clock_state(engine):
    yield
    with engine.begin() as connection:
        # Rows committed by the producers under test.
        connection.execute(text(
            "DELETE FROM worker_registry WHERE id = 'position-monitor-primary' "
            "AND instance_id = 'clock-test'"))
        connection.execute(text(
            "DELETE FROM critical_evidence_checks WHERE evidence_key = 'clock'"))
        connection.execute(text(
            "UPDATE service_incidents SET lifecycle_status = 'RESOLVED', "
            "resolved_at = now() "
            "WHERE (service = 'backend' AND (incident_type LIKE 'CLOCK_%' "
            "       OR incident_type LIKE 'LOCAL_CLOCK_DRIFT_%') "
            "       OR service = 'position_worker') "
            "AND lifecycle_status <> 'RESOLVED'"))


def incident(connection, key: str):
    return connection.execute(text(
        "SELECT severity, lifecycle_status, evidence FROM service_incidents "
        "WHERE incident_key = :key ORDER BY first_detected_at DESC LIMIT 1"
    ), {"key": key}).mappings().first()


def db_age_seconds(connection, column_sql: str, params: dict) -> float:
    return float(connection.execute(text(
        f"SELECT extract(epoch FROM clock_timestamp() - ({column_sql}))"
    ), params).scalar_one())


def heartbeat(engine, pid: int) -> None:
    worker.publish_heartbeat(
        engine,
        instance_id="clock-test",
        started_at=datetime.now(UTC),
        backend_pid=pid,
    )


# ---------------------------------------------------------------------------
# Reference clock itself
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_reference_clock_measures_and_corrects_a_skewed_process(engine, monkeypatch):
    clock = use_process_clock(monkeypatch, SKEW_SECONDS)
    assert not clock.calibrated
    evidence = reference_clock.calibrate(engine)
    assert evidence["status"] == "CALIBRATED"
    assert abs(evidence["local_minus_reference_ms"] - SKEW_SECONDS * 1000) < 200
    with engine.connect() as connection:
        database = connection.execute(text("SELECT clock_timestamp()")).scalar_one()
    corrected = reference_clock.reference_now()
    assert abs((corrected - database).total_seconds()) < 0.2
    # The drift is reported, not hidden by the correction.
    assert classify_local_drift(evidence, 500) == "DRIFT"


def test_uncalibrated_process_falls_back_to_its_local_clock():
    clock = ReferenceClock(wall_clock=lambda: 1_000.0)
    assert clock.evidence()["status"] == "UNCALIBRATED"
    assert clock.now() == datetime.fromtimestamp(1_000.0, UTC)
    assert classify_local_drift(clock.evidence(), 500) == "UNCALIBRATED"


def test_local_drift_classification_respects_uncertainty():
    def ev(offset, uncertainty):
        return {"status": "CALIBRATED", "local_minus_reference_ms": offset,
                "uncertainty_ms": uncertainty}

    assert classify_local_drift(ev(3000, 5), 500) == "DRIFT"
    assert classify_local_drift(ev(-3000, 5), 500) == "DRIFT"
    assert classify_local_drift(ev(10, 5), 500) == "OK"
    assert classify_local_drift(ev(490, 20), 500) == "UNCERTAIN"


# ---------------------------------------------------------------------------
# Worker clock +3 s
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_worker_clock_ahead_still_publishes_a_current_heartbeat(
    engine, lock_pid, monkeypatch, clean_clock_state
):
    use_process_clock(monkeypatch, SKEW_SECONDS)
    heartbeat(engine, lock_pid)
    with engine.connect() as connection:
        age = db_age_seconds(
            connection,
            "SELECT heartbeat_at FROM worker_registry "
            "WHERE id = 'position-monitor-primary'", {})
        # Stamped by PostgreSQL: neither in the future nor stale.
        assert 0 <= age < 1
        evidence = global_health_evidence(connection, feed_status="VERIFIED")
        assert evidence["heartbeat_age_seconds"] >= 0
        assert evidence["position_worker_state"] == "ACTIVE"
        meta = connection.execute(text(
            "SELECT metadata FROM worker_registry "
            "WHERE id = 'position-monitor-primary'")).scalar_one()
        # The worker's own drift is published as evidence.
        assert meta["local_clock"]["status"] == "CALIBRATED"
        assert meta["local_clock"]["local_minus_reference_ms"] > 2500
        drift = incident(
            connection, "backend:LOCAL_CLOCK_DRIFT_POSITION_MONITOR_PRIMARY")
        assert (drift["severity"], drift["lifecycle_status"]) == ("WARNING", "OPEN")


@pytest.mark.integration
def test_local_drift_warning_never_greens_or_blocks_health_by_itself(
    engine, lock_pid, monkeypatch, clean_clock_state
):
    use_process_clock(monkeypatch, SKEW_SECONDS)
    heartbeat(engine, lock_pid)  # opens the WARNING drift incident (committed)
    connection = engine.connect()
    transaction = connection.begin()
    try:
        now = connection.execute(text("SELECT clock_timestamp()")).scalar_one()
        neutralize_shared_state(connection)
        # Re-open only the drift incident inside this scenario.
        connection.execute(text(
            "UPDATE service_incidents SET lifecycle_status = 'OPEN', "
            "resolved_at = NULL WHERE incident_key = "
            "'backend:LOCAL_CLOCK_DRIFT_POSITION_MONITOR_PRIMARY' "
            "AND incident_id = (SELECT incident_id FROM service_incidents "
            "WHERE incident_key = "
            "'backend:LOCAL_CLOCK_DRIFT_POSITION_MONITOR_PRIMARY' "
            "ORDER BY first_detected_at DESC LIMIT 1)"))
        seed_verified_foundation(connection, lock_pid, now)
        seed_all_verified(connection, now)
        evidence = global_health_evidence(connection, feed_status="VERIFIED")
        assert evidence["unresolved_high_incidents"] == 0
        assert evidence["unresolved_critical_incidents"] == 0
        assert "clock_offset_critical" not in evidence["reasons"]
        assert evidence["watchdog_status"] == "CONNECTED"
    finally:
        transaction.rollback()
        connection.close()


# ---------------------------------------------------------------------------
# Watchdog clock +3 s
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_watchdog_clock_ahead_is_not_reported_stale(
    engine, lock_pid, monkeypatch, clean_clock_state
):
    heartbeat(engine, lock_pid)  # worker with a correct clock
    use_process_clock(monkeypatch, SKEW_SECONDS)  # watchdog runs 3 s ahead
    result = watchdog.inspect_worker(engine)
    assert result["state"] == "CONNECTED", result
    watchdog.record_watchdog_result(engine, result, latency_ms=1)
    with engine.connect() as connection:
        age = db_age_seconds(
            connection,
            "SELECT checked_at FROM service_health WHERE service = "
            "'position_worker' ORDER BY checked_at DESC, id DESC LIMIT 1", {})
        assert 0 <= age < 1
        # Before the fix this read was negative (about -3 s) and STALE.
        evidence = global_health_evidence(connection, feed_status="VERIFIED")
        assert evidence["watchdog_age_seconds"] >= 0
        assert evidence["watchdog_status"] == "CONNECTED"
        drift = incident(
            connection, "backend:LOCAL_CLOCK_DRIFT_POSITION_WORKER_WATCHDOG")
        assert (drift["severity"], drift["lifecycle_status"]) == ("WARNING", "OPEN")


# ---------------------------------------------------------------------------
# Negative ages are still rejected; genuine staleness is still detected
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_future_and_stale_timestamps_still_fail_closed(engine, lock_pid):
    connection = engine.connect()
    transaction = connection.begin()
    try:
        now = connection.execute(text("SELECT clock_timestamp()")).scalar_one()
        neutralize_shared_state(connection)
        seed_verified_foundation(connection, lock_pid, now)
        seed_all_verified(connection, now)

        def set_heartbeat(offset_seconds: float) -> None:
            connection.execute(text(
                "UPDATE worker_registry SET heartbeat_at = clock_timestamp() "
                "+ make_interval(secs => :s) "
                "WHERE id = 'position-monitor-primary'"), {"s": offset_seconds})

        def set_watchdog(offset_seconds: float) -> None:
            connection.execute(text(
                "INSERT INTO service_health (service, state, latency_ms, detail, "
                "checked_at) VALUES ('position_worker', 'CONNECTED', 1, "
                "CAST('{}' AS jsonb), clock_timestamp() "
                "+ make_interval(secs => :s))"), {"s": offset_seconds})

        # Genuine stale heartbeat (25 s > 20 s threshold).
        set_heartbeat(-25)
        evidence = global_health_evidence(connection, feed_status="VERIFIED")
        assert evidence["position_worker_state"] == "DEGRADED"
        assert evidence["state"] != "HEALTHY"
        row = connection.execute(text(
            "SELECT state, heartbeat_at FROM worker_registry "
            "WHERE id = 'position-monitor-primary'")).mappings().one()
        reference = reference_clock.db_now(connection)
        assert watchdog.classify_worker(row, True, now=reference) == (
            "DEGRADED", "stale worker heartbeat")

        # A heartbeat from the future is still rejected.
        set_heartbeat(+3)
        evidence = global_health_evidence(connection, feed_status="VERIFIED")
        assert evidence["heartbeat_age_seconds"] < 0
        assert evidence["position_worker_state"] == "DEGRADED"
        row = connection.execute(text(
            "SELECT state, heartbeat_at FROM worker_registry "
            "WHERE id = 'position-monitor-primary'")).mappings().one()
        reference = reference_clock.db_now(connection)
        assert watchdog.classify_worker(row, True, now=reference)[0] == "DEGRADED"

        # Watchdog: a future check is STALE, an old one is STALE, a current
        # one is CONNECTED (thresholds unchanged: 30 s).
        set_heartbeat(0)
        set_watchdog(+3)
        assert global_health_evidence(
            connection, feed_status="VERIFIED")["watchdog_status"] == "STALE"
        # Only an old check remains (scenario rows are rolled back).
        connection.execute(text(
            "DELETE FROM service_health WHERE service = 'position_worker'"))
        set_watchdog(-31)
        assert global_health_evidence(
            connection, feed_status="VERIFIED")["watchdog_status"] == "STALE"
        set_watchdog(0)
        evidence = global_health_evidence(connection, feed_status="VERIFIED")
        assert evidence["watchdog_status"] == "CONNECTED"
        assert evidence["state"] == "HEALTHY"
    finally:
        transaction.rollback()
        connection.close()


# ---------------------------------------------------------------------------
# Reference clock check (SAFE_MODE) and incident recovery
# ---------------------------------------------------------------------------


def hyperliquid_sees(local_offset_ms: float):
    """Fake measurement: hyperliquid_time - local_time, as the real probe returns."""
    return lambda **_: {"offset_ms": local_offset_ms, "uncertainty_ms": 20.0,
                        "source": "test"}


@pytest.mark.integration
def test_worker_drift_alone_keeps_the_reference_clock_verified(
    engine, monkeypatch, clean_clock_state
):
    # The worker is 3 s ahead, so Hyperliquid looks 3 s behind it; the
    # PostgreSQL reference clock itself agrees with Hyperliquid.
    use_process_clock(monkeypatch, SKEW_SECONDS)
    result = clock_health.run_clock_check(
        engine, thresholds=EvidenceThresholds(),
        measure=hyperliquid_sees(-SKEW_SECONDS * 1000))
    assert result["status"] == "VERIFIED", result
    assert result["reference"] == reference_clock.REFERENCE
    assert abs(result["offset_ms"]) < 200
    assert result["local_offset_ms"] == -SKEW_SECONDS * 1000
    assert result["local_minus_reference_ms"] > 2500


@pytest.mark.integration
def test_reference_clock_drift_still_enters_safe_mode(
    engine, lock_pid, monkeypatch, clean_clock_state
):
    # The process agrees with PostgreSQL, but Hyperliquid is 3 s away from
    # both: the reference clock itself is unreliable.
    use_process_clock(monkeypatch, 0.0)
    result = clock_health.run_clock_check(
        engine, thresholds=EvidenceThresholds(),
        measure=hyperliquid_sees(-SKEW_SECONDS * 1000))
    assert result["status"] == "CRITICAL", result
    with engine.connect() as connection:
        row = incident(connection, "backend:CLOCK_SKEW_CRITICAL")
        assert (row["severity"], row["lifecycle_status"]) == ("CRITICAL", "OPEN")

    connection = engine.connect()
    transaction = connection.begin()
    try:
        now = connection.execute(text("SELECT clock_timestamp()")).scalar_one()
        neutralize_shared_state(connection)
        seed_verified_foundation(connection, lock_pid, now)
        seed_all_verified(connection, now)
        connection.execute(text(
            "UPDATE critical_evidence_checks SET status = 'CRITICAL' "
            "WHERE evidence_key = 'clock'"))
        evidence = global_health_evidence(connection, feed_status="VERIFIED")
        assert evidence["state"] == "SAFE_MODE"
        assert "clock_offset_critical" in evidence["reasons"]
    finally:
        transaction.rollback()
        connection.close()


@pytest.mark.integration
def test_reference_calibration_failure_is_unavailable_never_verified(
    engine, monkeypatch, clean_clock_state
):
    def no_reference(_engine, samples=3):
        raise RuntimeError("database clock unreachable")

    monkeypatch.setattr(clock_health, "calibrate", no_reference)
    result = clock_health.run_clock_check(
        engine, measure=hyperliquid_sees(0.0))
    assert result["status"] == "UNAVAILABLE"
    with engine.connect() as connection:
        status = connection.execute(text(
            "SELECT status FROM critical_evidence_checks "
            "WHERE evidence_key = 'clock'")).scalar_one()
    assert status == "UNAVAILABLE"


@pytest.mark.integration
def test_clock_incidents_recover_only_on_verified_measurement(
    engine, lock_pid, monkeypatch, clean_clock_state
):
    use_process_clock(monkeypatch, 0.0)
    thresholds = EvidenceThresholds()
    assert clock_health.run_clock_check(
        engine, thresholds=thresholds,
        measure=hyperliquid_sees(-3000.0))["status"] == "CRITICAL"
    # A failed measurement proves nothing: CRITICAL stays open.
    def unavailable(**_):
        raise clock_health.ClockMeasurementUnavailable("source down")

    assert clock_health.run_clock_check(
        engine, thresholds=thresholds, measure=unavailable)["status"] == "UNAVAILABLE"
    with engine.connect() as connection:
        assert incident(
            connection, "backend:CLOCK_SKEW_CRITICAL")["lifecycle_status"] == "OPEN"
    # A verified reference measurement resolves the clock incidents.
    assert clock_health.run_clock_check(
        engine, thresholds=thresholds,
        measure=hyperliquid_sees(0.0))["status"] == "VERIFIED"
    with engine.connect() as connection:
        for kind in ("CLOCK_SKEW_CRITICAL", "CLOCK_SOURCE_UNAVAILABLE"):
            row = incident(connection, f"backend:{kind}")
            assert row["lifecycle_status"] == "RESOLVED", kind

    # Local drift incident: opened while drifting, resolved once the
    # container clock is back within tolerance.
    use_process_clock(monkeypatch, SKEW_SECONDS)
    heartbeat(engine, lock_pid)
    key = "backend:LOCAL_CLOCK_DRIFT_POSITION_MONITOR_PRIMARY"
    with engine.connect() as connection:
        assert incident(connection, key)["lifecycle_status"] == "OPEN"
    use_process_clock(monkeypatch, 0.0)
    clock_health._LOCAL_DRIFT_STATE.clear()  # skip the 60 s write throttle
    heartbeat(engine, lock_pid)
    with engine.connect() as connection:
        assert incident(connection, key)["lifecycle_status"] == "RESOLVED"


# ---------------------------------------------------------------------------
# Worker restart
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_restarted_worker_with_skewed_clock_stamps_from_postgres_immediately(
    engine, lock_pid, monkeypatch, clean_clock_state
):
    # A restarted process starts uncalibrated with a skewed container clock.
    clock = use_process_clock(monkeypatch, SKEW_SECONDS)
    assert not clock.calibrated
    # Until calibration, reference_now() is the local clock: a stamp taken
    # from it lies in the future and readers reject it (fail closed).
    with engine.connect() as connection:
        early = clock.now()
        database = connection.execute(text("SELECT clock_timestamp()")).scalar_one()
    assert early - database > timedelta(seconds=2)

    # The first heartbeat is stamped by PostgreSQL itself and calibrates
    # the process; later in-process stamps are corrected.
    heartbeat(engine, lock_pid)
    assert clock.calibrated
    with engine.connect() as connection:
        age = db_age_seconds(
            connection,
            "SELECT heartbeat_at FROM worker_registry "
            "WHERE id = 'position-monitor-primary'", {})
        assert 0 <= age < 1
        database = connection.execute(text("SELECT clock_timestamp()")).scalar_one()
    assert abs((worker.utc_now() - database).total_seconds()) < 0.2


# ---------------------------------------------------------------------------
# Market worker clock +3 s, aged by the API
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_market_worker_clock_ahead_is_aged_correctly_by_the_api(
    engine, monkeypatch, clean_clock_state
):
    from types import SimpleNamespace

    from app.api.routes.health import websocket_evidence
    from app.workers import public_market_worker as market

    with engine.connect() as connection:
        before = connection.execute(text(
            "SELECT state, last_checked_at, last_connected_at, last_error, "
            "updated_at FROM system_connections "
            "WHERE id = 'hyperliquid_websocket'")).mappings().one()
    use_process_clock(monkeypatch, SKEW_SECONDS)
    reference_clock.calibrate(engine)  # what main() does at startup
    lock_connection = engine.connect()
    try:
        pid = lock_connection.execute(text("SELECT pg_backend_pid()")).scalar_one()
        frame_arrival = market.utc_now()  # corrected container clock
        market.publish_state(
            engine, lock_connection, pid, "CONNECTED", 5, frame_arrival)
        request = SimpleNamespace(app=SimpleNamespace(
            state=SimpleNamespace(engine=engine)))
        evidence = websocket_evidence(request)
        # Before the fix the heartbeat and frame looked ~3 s in the future
        # and the feed was reported disconnected.
        assert evidence["connected"] is True, evidence
        assert evidence["feed_age_seconds"] >= 0
        with engine.connect() as connection:
            age = db_age_seconds(
                connection,
                "SELECT heartbeat_at FROM worker_registry "
                "WHERE id = 'public-market-primary'", {})
            assert 0 <= age < 1
            drift = incident(
                connection, "backend:LOCAL_CLOCK_DRIFT_PUBLIC_MARKET_PRIMARY")
            assert (drift["severity"], drift["lifecycle_status"]) == (
                "WARNING", "OPEN")
    finally:
        lock_connection.close()
        with engine.begin() as connection:
            connection.execute(text(
                "DELETE FROM worker_registry WHERE id = 'public-market-primary' "
                "AND instance_id = :instance"), {"instance": market.INSTANCE_ID})
            connection.execute(text(
                "DELETE FROM market_feed_freshness WHERE feed_key = :key"),
                {"key": market.FEED_KEY})
            connection.execute(text(
                "UPDATE system_connections SET state = :state, "
                "last_checked_at = :last_checked_at, "
                "last_connected_at = :last_connected_at, "
                "last_error = :last_error, updated_at = :updated_at "
                "WHERE id = 'hyperliquid_websocket'"), dict(before))


@pytest.mark.integration
def test_drift_incident_failure_never_breaks_the_heartbeat(
    engine, lock_pid, monkeypatch, clean_clock_state
):
    from app.services import service_incidents

    def broken(*_args, **_kwargs):
        raise RuntimeError("incident store unavailable")

    monkeypatch.setattr(service_incidents, "open_or_observe_incident", broken)
    use_process_clock(monkeypatch, SKEW_SECONDS)
    assert worker.publish_heartbeat(
        engine, instance_id="clock-test", started_at=datetime.now(UTC),
        backend_pid=lock_pid) is True
    with engine.connect() as connection:
        age = db_age_seconds(
            connection,
            "SELECT heartbeat_at FROM worker_registry "
            "WHERE id = 'position-monitor-primary'", {})
    assert 0 <= age < 1
    # Not marked as synchronized: the next heartbeat retries.
    assert "position-monitor-primary" not in clock_health._LOCAL_DRIFT_STATE


# ---------------------------------------------------------------------------
# C2: local wall-clock jump after calibration
# ---------------------------------------------------------------------------


class SteppableWallClock:
    """A container wall clock that can jump (NTP step, VM migration)."""

    def __init__(self, skew_seconds: float = 0.0) -> None:
        self.step = skew_seconds

    def __call__(self) -> float:
        return time.time() + self.step


@pytest.mark.integration
def test_wall_clock_jump_after_calibration_does_not_move_reference_time(
    engine, monkeypatch
):
    wall = SteppableWallClock()
    clock = ReferenceClock(wall_clock=wall)
    monkeypatch.setattr(reference_clock, "REFERENCE_CLOCK", clock)
    reference_clock.calibrate(engine)
    wall.step = 5.0  # the container's wall clock jumps 5 s forward
    with engine.connect() as connection:
        database = connection.execute(text("SELECT clock_timestamp()")).scalar_one()
    # Anchored to monotonic time: the jump does not leak into reference time.
    assert abs((reference_clock.reference_now() - database).total_seconds()) < 0.2
    # ...but the drift is visible immediately, before any new sample.
    evidence = reference_clock.local_clock_evidence()
    assert evidence["local_minus_reference_ms"] > 4800
    assert classify_local_drift(evidence, 500) == "DRIFT"


def _sample(reference_s: float, monotonic_s: float, offset_ms: float, rtt_ms: float):
    return reference_clock.ClockSample(
        reference_at=datetime.fromtimestamp(reference_s, UTC),
        monotonic_at=monotonic_s,
        local_minus_reference_ms=offset_ms,
        uncertainty_ms=rtt_ms / 2 + 1,
        rtt_ms=rtt_ms,
    )


def test_contradicted_sample_replaces_a_tighter_one_immediately():
    clock = ReferenceClock(wall_clock=lambda: 0.0, monotonic=lambda: 0.0)
    tight = _sample(1_000.0, 100.0, 0.0, rtt_ms=2.0)
    assert clock.observe(tight) is True
    # Consistent but looser: the tighter sample is kept.
    assert clock.observe(_sample(1_010.0, 110.0, 0.5, rtt_ms=10.0)) is False
    # Looser but contradicting the reference prediction by 1 s: replaced.
    jumped_reference = _sample(1_021.0, 120.0, 0.5, rtt_ms=10.0)
    assert clock.observe(jumped_reference) is True
    # Looser but the wall-clock offset moved by 3 s: replaced.
    jumped_wall = _sample(1_031.0, 130.0, 3_000.0, rtt_ms=12.0)
    assert clock.observe(jumped_wall) is True
    # After the sample lifetime the newest sample always wins.
    clock.observe(_sample(1_032.0, 131.0, 3_000.0, rtt_ms=1.0))
    assert clock.observe(_sample(1_100.0, 199.0, 3_000.0, rtt_ms=40.0)) is True


# ---------------------------------------------------------------------------
# C4: PostgreSQL unavailable
# ---------------------------------------------------------------------------


@pytest.fixture
def unreachable_engine():
    from sqlalchemy import create_engine

    engine = create_engine(
        "postgresql+psycopg://nobody:nothing@127.0.0.1:1/none",
        connect_args={"connect_timeout": 1},
    )
    yield engine
    engine.dispose()


def test_postgres_unavailable_never_reports_ready_or_connected(
    unreachable_engine, monkeypatch
):
    from types import SimpleNamespace

    from fastapi import Response

    from app.api.routes.health import health_ready, websocket_evidence

    clock = use_process_clock(monkeypatch, SKEW_SECONDS)
    request = SimpleNamespace(app=SimpleNamespace(
        state=SimpleNamespace(engine=unreachable_engine)))
    # No reference clock: the market feed is never connected...
    assert websocket_evidence(request)["connected"] is False
    # ...and readiness is not ready, never HEALTHY.
    response = Response()
    body = health_ready(request, response)
    assert body["ready"] is False
    assert body["database_status"] == "unreachable"
    assert body["global_health"] != "HEALTHY"
    assert response.status_code == 503
    # No calibration sample came from a failed database.
    assert not clock.calibrated


def test_postgres_unavailable_watchdog_records_unavailable_without_raising(
    unreachable_engine, monkeypatch
):
    use_process_clock(monkeypatch, SKEW_SECONDS)
    result = watchdog.inspect_and_record(unreachable_engine)
    assert result["state"] == "UNAVAILABLE"
    assert result["incident_type"] == "DATABASE_CONNECTIVITY_FAILURE"


def test_postgres_unavailable_db_now_raises_and_does_not_calibrate(
    unreachable_engine, monkeypatch
):
    clock = use_process_clock(monkeypatch, SKEW_SECONDS)
    with pytest.raises(OperationalError):
        reference_clock.calibrate(unreachable_engine)
    assert not clock.calibrated


@pytest.mark.integration
def test_failed_reference_calibration_never_yields_healthy(
    engine, lock_pid, monkeypatch, clean_clock_state
):
    def no_reference(_engine, samples=3):
        raise RuntimeError("database clock unreachable")

    monkeypatch.setattr(clock_health, "calibrate", no_reference)
    assert clock_health.run_clock_check(
        engine, measure=hyperliquid_sees(0.0))["status"] == "UNAVAILABLE"
    connection = engine.connect()
    transaction = connection.begin()
    try:
        now = connection.execute(text("SELECT clock_timestamp()")).scalar_one()
        neutralize_shared_state(connection)
        seed_verified_foundation(connection, lock_pid, now)
        seed_all_verified(connection, now)
        connection.execute(text(
            "UPDATE critical_evidence_checks SET status = 'UNAVAILABLE' "
            "WHERE evidence_key = 'clock'"))
        evidence = global_health_evidence(connection, feed_status="VERIFIED")
        assert evidence["state"] != "HEALTHY"
        assert "clock" in evidence["unverified_critical_evidence"]
        assert evidence["new_risk_gate"] == "BLOCKED"
    finally:
        transaction.rollback()
        connection.close()


# ---------------------------------------------------------------------------
# C1 + C4: worker clock +3 s on source snapshots; external time intact
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_worker_clock_ahead_source_observation_uses_reference_time(
    engine, monkeypatch
):
    from app.services.critical_evidence import record_source_observation
    from app.services.hyperliquid_account_state import parse_clearinghouse_state
    from app.services.position_snapshot_processor import validate_snapshot
    from tests.evidence_helpers import add_monitored_wallet

    use_process_clock(monkeypatch, SKEW_SECONDS)
    reference_clock.calibrate(engine)
    connection = engine.connect()
    transaction = connection.begin()
    try:
        neutralize_shared_state(connection)
        wallet, candidate = add_monitored_wallet(connection)
        # Hyperliquid's own time, 1.234 s in the past: must be kept as is.
        database_ms = int(connection.execute(text(
            "SELECT extract(epoch FROM clock_timestamp()) * 1000"
        )).scalar_one())
        source_ms = database_ms - 1234
        snapshot = parse_clearinghouse_state(
            wallet, {"assetPositions": [], "time": source_ms})
        assert snapshot.source_time_ms == source_ms  # external time intact
        validated = validate_snapshot(snapshot)
        record_source_observation(
            connection,
            wallet=validated["wallet"],
            trader_candidate_id=candidate,
            observed_at=validated["observed_at"],
            source_time=validated["source_at"],
            observation_status="ACCEPTED",
            state_hash="test",
            persisted=True,
        )
        row = connection.execute(text(
            "SELECT extract(epoch FROM clock_timestamp() - last_success_at) "
            "AS age, extract(epoch FROM last_source_time) * 1000 AS source_ms "
            "FROM wallet_source_evidence WHERE wallet_address = :wallet"
        ), {"wallet": wallet}).mappings().one()
        # Before C1 this age was about -3 s (worker wall clock).
        assert 0 <= float(row["age"]) < 1
        assert int(round(float(row["source_ms"]))) == source_ms
    finally:
        transaction.rollback()
        connection.close()


def test_worker_path_modules_take_no_raw_local_timestamps():
    """Regression guard: internal stamps in the worker/health path go through
    app.core.reference_clock, never the container wall clock directly."""
    import inspect
    import re

    from app.api.routes import health
    from app.services import (
        critical_evidence,
        hyperliquid_account_state,
        position_backfill_recovery,
        position_reconciliation,
        service_incidents,
        signal_state,
    )
    from app.workers import public_market_worker

    raw = re.compile(r"datetime\.now\(|time\.time\(\)")
    for module in (
        worker, watchdog, public_market_worker, clock_health, critical_evidence,
        hyperliquid_account_state, position_backfill_recovery,
        position_reconciliation, service_incidents, signal_state,
    ):
        source = inspect.getsource(module)
        assert not raw.search(source), module.__name__
    # health.py keeps one wall-clock call: the informational checked_at
    # string of /health/live, which nothing ages.
    assert len(raw.findall(inspect.getsource(health))) == 1


# ---------------------------------------------------------------------------
# C4: incident recovery and deduplication
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_local_drift_incident_is_deduplicated_per_process(
    engine, monkeypatch, clean_clock_state
):
    tick = [1_000.0]
    use_process_clock(monkeypatch, SKEW_SECONDS)
    reference_clock.calibrate(engine)
    evidence = reference_clock.local_clock_evidence()

    def sync(producer: str) -> None:
        with engine.begin() as connection:
            clock_health.sync_local_clock_drift(
                connection, producer=producer, evidence=evidence,
                stamp=reference_clock.db_now(connection),
                monotonic=lambda: tick[0])

    def occurrences(producer: str) -> list:
        key = f"backend:{clock_health.local_drift_incident_type(producer)}"
        with engine.connect() as connection:
            return connection.execute(text(
                "SELECT lifecycle_status, occurrence_count FROM service_incidents "
                "WHERE incident_key = :key AND lifecycle_status <> 'RESOLVED'"
            ), {"key": key}).all()

    sync("dedup-a")
    sync("dedup-a")  # within the throttle window: no write
    assert [tuple(r) for r in occurrences("dedup-a")] == [("OPEN", 1)]
    tick[0] += clock_health.LOCAL_DRIFT_SYNC_SECONDS + 1
    sync("dedup-a")  # same identity, one more occurrence
    assert [tuple(r) for r in occurrences("dedup-a")] == [("OPEN", 2)]
    sync("dedup-b")  # another process has its own identity
    assert [tuple(r) for r in occurrences("dedup-b")] == [("OPEN", 1)]
    assert [tuple(r) for r in occurrences("dedup-a")] == [("OPEN", 2)]


@pytest.mark.integration
def test_repeated_reference_clock_critical_is_one_incident(
    engine, monkeypatch, clean_clock_state
):
    use_process_clock(monkeypatch, 0.0)
    for _ in range(3):
        assert clock_health.run_clock_check(
            engine, measure=hyperliquid_sees(-3000.0))["status"] == "CRITICAL"
    with engine.connect() as connection:
        rows = connection.execute(text(
            "SELECT occurrence_count FROM service_incidents "
            "WHERE incident_key = 'backend:CLOCK_SKEW_CRITICAL' "
            "AND lifecycle_status = 'OPEN'")).scalars().all()
    assert rows == [3]
