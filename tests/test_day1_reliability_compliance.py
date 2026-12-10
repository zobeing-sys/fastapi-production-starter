"""Day-1 reliability: feed classes, signal state machine, rate-limit
priorities, reconciliation vocabulary, execution readiness and controlled
failures (zombie socket, disconnect/reconnect, worker restart, database
outage and restoration).

PostgreSQL integration. Scenario checks run in rolled-back transactions
with explicit evaluation times; the few committed writes are restored.

Synthetic evidence only. NO TRADING. NO SIGNING. NO ORDERS.
"""

from __future__ import annotations

import asyncio
import json
import pathlib
import random
import re
import socket
import threading
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError, OperationalError

from app.api.routes.health import router as health_router
from app.core.config import get_settings
from app.db.session import create_engine_from_settings, create_session_factory
from app.services import hyperliquid_account_state, rate_limit_priority
from app.services import trader_discovery as discovery
from app.services.critical_evidence import EvidenceThresholds
from app.services.day1_readiness import (
    BLOCKED_ASSET_RISK,
    BLOCKED_CLOCK_HEALTH,
    BLOCKED_RATE_LIMIT,
    BLOCKED_RECONCILIATION,
    BLOCKED_SAFE_MODE,
    BLOCKED_STALE_SIGNAL,
    CONSISTENT,
    EXECUTION_READINESS_STATES,
    FOUNDATION_READY,
    MISMATCH_DETECTED,
    NOT_APPLICABLE_DAY_1,
    RECONCILED,
    RECONCILIATION_STATES,
    RECONCILING,
    REQUIRES_REVIEW,
    classify_reconciliation_state,
    execution_readiness,
)
from app.services.feed_freshness import (
    FEED_CLASSES,
    collect_feed_freshness,
    load_policies,
)
from app.services.rate_limit_priority import (
    CURRENT_STATE_CONFIRMATION,
    HYPERLIQUID_INFO,
    NANSEN,
    NANSEN_DISCOVERY,
    RECONCILIATION,
    SOURCE_MONITORING,
    WORK_CLASS_PRIORITY,
    ProviderRateLimiter,
    RateLimitDenied,
    get_limiter,
    persist_rate_limit_status,
    rate_limit_evidence,
    request_priority,
)
from app.services.service_incidents import global_health_evidence
from app.services.signal_state import (
    BACKFILLING,
    DEGRADED,
    DISCONNECTED,
    LIVE,
    MARKET_DATA_FEED,
    RECONNECTING,
    RECOVERED,
    SIGNAL_STATES,
    SOURCE_USER_FEED,
    SUSPECTED_STALE,
    SignalObservation,
    evaluate_and_persist_signal_states,
    next_signal_state,
    signal_incident_key,
)
from app.services.signal_state import RECONCILING as SIG_RECONCILING
from app.workers import position_monitor_worker, public_market_worker
from tests.evidence_helpers import (
    LOCK_KEY,
    add_monitored_wallet,
    neutralize_shared_state,
    seed_all_verified,
    seed_verified_foundation,
    set_check,
    set_wallet_evidence,
)

FEED_KEY = "hyperliquid_ws:allMids"
T = EvidenceThresholds()
TOKEN = "reliability-test-token-1234567890"


# ---------------------------------------------------------------------------
# Fixtures and helpers
# ---------------------------------------------------------------------------


@pytest.fixture
def engine(migrated_postgres):
    engine = create_engine_from_settings(migrated_postgres)
    yield engine
    engine.dispose()


@pytest.fixture
def tx(engine):
    connection = engine.connect()
    transaction = connection.begin()
    try:
        neutralize_shared_state(connection)
        # Signal incidents committed by earlier runs are hidden in this
        # transaction only.
        connection.execute(text(
            "DELETE FROM service_incidents WHERE incident_type LIKE 'SIGNAL_LOSS_%'"
        ))
        connection.execute(text("DELETE FROM signal_state_transitions"))
        yield connection
    finally:
        transaction.rollback()
        connection.close()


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


def ago(now: datetime, seconds: float | None) -> datetime | None:
    return None if seconds is None else now - timedelta(seconds=seconds)


def set_market(tx, now, *, socket="CONNECTED", message_age=1.0, published_age=1.0,
               connected_age=None, disconnected_age=None, disconnects=0):
    tx.execute(text("""
        INSERT INTO market_feed_freshness
            (feed_key, source, channel, producer, socket_state, last_message_at,
             message_count, last_published_at, last_connected_at,
             last_disconnected_at, disconnect_count)
        VALUES (:key, 'hyperliquid_ws', 'allMids', 'test', :socket, :message,
                10, :published, :connected, :disconnected, :disconnects)
        ON CONFLICT (feed_key) DO UPDATE SET
            socket_state = EXCLUDED.socket_state,
            last_message_at = EXCLUDED.last_message_at,
            last_published_at = EXCLUDED.last_published_at,
            last_connected_at = EXCLUDED.last_connected_at,
            last_disconnected_at = EXCLUDED.last_disconnected_at,
            disconnect_count = EXCLUDED.disconnect_count
    """), {"key": FEED_KEY, "socket": socket, "message": ago(now, message_age),
           "published": ago(now, published_age),
           "connected": ago(now, connected_age),
           "disconnected": ago(now, disconnected_age),
           "disconnects": disconnects})


def set_wallet(tx, wallet, now, *, success_age=2.0, attempt_age=None,
               status="OBSERVED", failure_age=None, failures=0,
               recon="VERIFIED", recon_age=2.0, method="CONTINUOUS_SNAPSHOT"):
    success = ago(now, success_age)
    attempt = ago(now, attempt_age if attempt_age is not None else success_age)
    tx.execute(text("""
        INSERT INTO wallet_source_evidence
            (wallet_address, last_attempt_at, last_success_at, last_source_time,
             last_failure_at, consecutive_failures, last_observation_status,
             reconciliation_status, reconciliation_method,
             reconciliation_checked_at, mismatch_detected_at, updated_at)
        VALUES (:wallet, :attempt, :success, :success, :failure, :failures,
                :status, :recon, :method, :checked,
                CASE WHEN :recon = 'MISMATCH' THEN CAST(:checked AS timestamptz)
                END, :now)
        ON CONFLICT (wallet_address) DO UPDATE SET
            last_attempt_at = EXCLUDED.last_attempt_at,
            last_success_at = EXCLUDED.last_success_at,
            last_source_time = EXCLUDED.last_source_time,
            last_failure_at = EXCLUDED.last_failure_at,
            consecutive_failures = EXCLUDED.consecutive_failures,
            last_observation_status = EXCLUDED.last_observation_status,
            reconciliation_status = EXCLUDED.reconciliation_status,
            reconciliation_method = EXCLUDED.reconciliation_method,
            reconciliation_checked_at = EXCLUDED.reconciliation_checked_at,
            mismatch_detected_at = EXCLUDED.mismatch_detected_at
    """), {"wallet": wallet, "attempt": attempt, "success": success,
           "failure": ago(now, failure_age), "failures": failures,
           "status": status, "recon": recon, "method": method,
           "checked": ago(now, recon_age), "now": now})


def evaluate(tx, now):
    return evaluate_and_persist_signal_states(tx, now=now, thresholds=T)


def signal(tx, feed_class, subject):
    return tx.execute(text("""
        SELECT state, reason, outage_started_at, recovery_started_at
        FROM signal_states WHERE feed_class = :fc AND subject_key = :s
    """), {"fc": feed_class, "s": subject}).mappings().one_or_none()


def transitions(tx, feed_class, subject):
    return [
        (r[0], r[1]) for r in tx.execute(text("""
            SELECT from_state, to_state FROM signal_state_transitions
            WHERE feed_class = :fc AND subject_key = :s ORDER BY id
        """), {"fc": feed_class, "s": subject}).all()
    ]


def incidents(tx, key):
    return tx.execute(text("""
        SELECT lifecycle_status, occurrence_count, severity
        FROM service_incidents WHERE incident_key = :key
        ORDER BY first_detected_at
    """), {"key": key}).mappings().all()


def seed_rate_limit_ok(tx, now, monkeypatch):
    monkeypatch.setenv("HYPERLIQUID_INFO_MAX_REQUESTS_PER_MINUTE", "100")
    persist_rate_limit_status(tx, HYPERLIQUID_INFO, producer="test", now=now)


def seed_market_worker_heartbeat(tx, now):
    tx.execute(text("""
        INSERT INTO worker_registry (id, role, instance_id, state, heartbeat_at,
                                     started_at, metadata)
        VALUES ('public-market-primary', 'market_data', 'test', 'ACTIVE', :now,
                :now, CAST('{}' AS jsonb))
        ON CONFLICT (id) DO UPDATE SET role = EXCLUDED.role,
            state = EXCLUDED.state, heartbeat_at = EXCLUDED.heartbeat_at
    """), {"now": now})


def seed_ready(tx, lock_pid, monkeypatch) -> tuple[datetime, str]:
    """Everything a FOUNDATION_READY Day-1 state needs, all synthetic."""
    now = datetime.now(UTC)
    seed_verified_foundation(tx, lock_pid, now)
    seed_market_worker_heartbeat(tx, now)
    wallet = seed_all_verified(tx, now)
    seed_rate_limit_ok(tx, now, monkeypatch)
    return now, wallet


# ---------------------------------------------------------------------------
# Task 1 - feed classes and freshness
# ---------------------------------------------------------------------------


def test_every_feed_class_has_its_own_policy():
    policies = load_policies(environ={}, thresholds=T)
    assert set(policies) == set(FEED_CLASSES)
    criticals = {p.critical_threshold for p in policies.values() if p.day1_active}
    assert len(criticals) > 1, "no universal inactivity threshold"
    for policy in policies.values():
        assert policy.freshness_target <= policy.warning_threshold
        assert policy.warning_threshold < policy.critical_threshold
        assert policy.recovery_condition
    # Never fresher than what Global Health already calls stale.
    assert policies["MARKET_DATA_FEED"].critical_threshold == (
        T.market_feed_stale_seconds
    )
    assert policies["SOURCE_USER_FEED"].critical_threshold == (
        T.source_state_stale_seconds
    )
    assert policies["RECONCILIATION_JOB"].critical_threshold == (
        T.reconciliation_stale_seconds
    )
    assert policies["ASSET_RISK_DATA_FEED"].critical_threshold == (
        T.asset_risk_stale_seconds
    )
    assert policies["USER_ACCOUNT_FEED"].day1_active is False


def test_feed_policy_overrides_validated():
    env = {"FOMOCOPY_FEED_MARKET_DATA_FEED_WARNING_THRESHOLD": "20"}
    assert load_policies(env, T)["MARKET_DATA_FEED"].warning_threshold == 20
    bad = {"FOMOCOPY_FEED_MARKET_DATA_FEED_WARNING_THRESHOLD": "999"}
    default = load_policies({}, T)["MARKET_DATA_FEED"]
    assert load_policies(bad, T)["MARKET_DATA_FEED"] == default
    junk = {"FOMOCOPY_FEED_SOURCE_USER_FEED_CRITICAL_THRESHOLD": "-5"}
    assert load_policies(junk, T)["SOURCE_USER_FEED"] == (
        load_policies({}, T)["SOURCE_USER_FEED"]
    )


@pytest.mark.integration
def test_feed_freshness_by_class_uses_class_thresholds(tx, lock_pid):
    now = datetime.now(UTC)
    seed_verified_foundation(tx, lock_pid, now)
    seed_market_worker_heartbeat(tx, now)
    wallet, _ = add_monitored_wallet(tx)
    # The same 40 s age means different things for different classes.
    set_market(tx, now, message_age=40)
    set_wallet(tx, wallet, now, success_age=40, recon_age=40)
    set_check(tx, "asset_risk", now, status="AVAILABLE", age=40)
    result = collect_feed_freshness(tx, now=now, thresholds=T)
    assert result["MARKET_DATA_FEED"]["health_status"] == "WARNING"
    assert result["SOURCE_USER_FEED"]["health_status"] == "FRESH"
    assert result["RECONCILIATION_JOB"]["health_status"] == "FRESH"
    assert result["ASSET_RISK_DATA_FEED"]["health_status"] == "FRESH"
    assert result["INFRASTRUCTURE_HEARTBEAT"]["health_status"] == "FRESH"
    assert result["USER_ACCOUNT_FEED"]["health_status"] == NOT_APPLICABLE_DAY_1
    for value in result.values():
        for field in ("freshness_target_seconds", "warning_threshold_seconds",
                      "critical_threshold_seconds", "recovery_condition",
                      "last_update_at", "health_status"):
            assert field in value

    set_market(tx, now, message_age=50)
    set_wallet(tx, wallet, now, success_age=50, recon_age=50)
    result = collect_feed_freshness(tx, now=now, thresholds=T)
    assert result["MARKET_DATA_FEED"]["health_status"] == "CRITICAL"
    assert result["SOURCE_USER_FEED"]["health_status"] == "WARNING"
    assert result["RECONCILIATION_JOB"]["health_status"] == "FRESH"

    set_wallet(tx, wallet, now, success_age=70, recon_age=130)
    result = collect_feed_freshness(tx, now=now, thresholds=T)
    assert result["SOURCE_USER_FEED"]["health_status"] == "CRITICAL"
    assert result["RECONCILIATION_JOB"]["health_status"] == "CRITICAL"


@pytest.mark.integration
def test_feed_freshness_fails_closed_without_evidence(tx):
    tx.execute(text("DELETE FROM worker_registry WHERE id = ANY(:ids)"),
               {"ids": ["position-monitor-primary", "public-market-primary"]})
    result = collect_feed_freshness(tx, now=datetime.now(UTC), thresholds=T)
    for feed_class in ("INFRASTRUCTURE_HEARTBEAT", "MARKET_DATA_FEED",
                       "SOURCE_USER_FEED", "RECONCILIATION_JOB",
                       "ASSET_RISK_DATA_FEED"):
        assert result[feed_class]["health_status"] == "UNVERIFIED", feed_class


@pytest.mark.integration
def test_quiet_trader_with_fresh_snapshots_stays_live(tx, lock_pid, monkeypatch):
    """No positions and no position changes: fresh snapshots keep it LIVE."""
    now, wallet = seed_ready(tx, lock_pid, monkeypatch)
    for step in range(5):
        moment = now + timedelta(seconds=10 * step)
        set_market(tx, moment)
        set_wallet(tx, wallet, moment)  # same empty state, new snapshot
        evaluate(tx, moment)
    assert signal(tx, SOURCE_USER_FEED, wallet)["state"] == LIVE
    # One initial transition, no churn from repeated quiet snapshots.
    assert transitions(tx, SOURCE_USER_FEED, wallet) == [(None, LIVE)]
    events = tx.execute(text(
        "SELECT count(*) FROM trader_position_events WHERE wallet_address = :w"
    ), {"w": wallet}).scalar_one()
    assert events == 0
    freshness = collect_feed_freshness(tx, now=now + timedelta(seconds=40),
                                       thresholds=T)
    assert freshness["SOURCE_USER_FEED"]["health_status"] == "FRESH"


# ---------------------------------------------------------------------------
# Task 2 - signal state machine (controlled failures)
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_zombie_websocket_detected_from_data_not_socket(tx):
    now = datetime.now(UTC)
    set_market(tx, now)
    evaluate(tx, now)
    assert signal(tx, MARKET_DATA_FEED, FEED_KEY)["state"] == LIVE
    # Socket still reports CONNECTED and the producer keeps publishing,
    # but no allMids frame arrived: suspected, then degraded.
    later = now + timedelta(seconds=35)
    set_market(tx, later, socket="CONNECTED", message_age=35, published_age=1)
    evaluate(tx, later)
    assert signal(tx, MARKET_DATA_FEED, FEED_KEY)["state"] == SUSPECTED_STALE
    zombie = now + timedelta(seconds=50)
    set_market(tx, zombie, socket="CONNECTED", message_age=50, published_age=1)
    evaluate(tx, zombie)
    row = signal(tx, MARKET_DATA_FEED, FEED_KEY)
    assert row["state"] == DEGRADED
    assert row["reason"] == "zombie_connection_no_fresh_data"
    key = signal_incident_key(MARKET_DATA_FEED, FEED_KEY)
    assert [r["lifecycle_status"] for r in incidents(tx, key)] == ["OPEN"]
    assert incidents(tx, key)[0]["severity"] == "HIGH"


@pytest.mark.integration
def test_silent_producer_is_not_trusted(tx):
    now = datetime.now(UTC)
    set_market(tx, now, socket="CONNECTED", message_age=1, published_age=600)
    evaluate(tx, now)
    row = signal(tx, MARKET_DATA_FEED, FEED_KEY)
    assert row["state"] == DEGRADED
    assert row["reason"] == "producer_silent"


@pytest.fixture
def market_sandbox(engine):
    """Save and restore every shared row the real market worker writes."""
    with engine.connect() as connection:
        saved_worker = connection.execute(text(
            "SELECT * FROM worker_registry WHERE id = :id"
        ), {"id": public_market_worker.WORKER_ID}).mappings().one_or_none()
        saved_conn = connection.execute(text(
            "SELECT state, last_checked_at, last_connected_at, last_error, "
            "updated_at FROM system_connections WHERE id = 'hyperliquid_websocket'"
        )).mappings().one_or_none()
        saved_feed = connection.execute(text(
            "SELECT * FROM market_feed_freshness WHERE feed_key = :k"
        ), {"k": FEED_KEY}).mappings().one_or_none()
    with engine.begin() as connection:
        connection.execute(text(
            "DELETE FROM market_feed_freshness WHERE feed_key = :k"
        ), {"k": FEED_KEY})
    try:
        yield
    finally:
        with engine.begin() as connection:
            connection.execute(text(
                "DELETE FROM market_feed_freshness WHERE feed_key = :k"
            ), {"k": FEED_KEY})
            if saved_feed is not None:
                connection.execute(text(
                    "INSERT INTO market_feed_freshness ("
                    + ", ".join(saved_feed.keys()) + ") VALUES ("
                    + ", ".join(f":{k}" for k in saved_feed.keys()) + ")"
                ), dict(saved_feed))
            if saved_worker is None:
                connection.execute(text(
                    "DELETE FROM worker_registry WHERE id = :id"
                ), {"id": public_market_worker.WORKER_ID})
            else:
                connection.execute(text(
                    "UPDATE worker_registry SET state = :state, "
                    "heartbeat_at = :heartbeat_at, instance_id = :instance_id, "
                    "metadata = CAST(:metadata AS jsonb) WHERE id = :id"
                ), {**dict(saved_worker),
                    "metadata": json.dumps(saved_worker["metadata"])})
            if saved_conn is not None:
                connection.execute(text(
                    "UPDATE system_connections SET state = :state, "
                    "last_checked_at = :last_checked_at, "
                    "last_connected_at = :last_connected_at, "
                    "last_error = :last_error, updated_at = :updated_at "
                    "WHERE id = 'hyperliquid_websocket'"
                ), dict(saved_conn))


class ZombieSocket:
    """An open WebSocket that answers nothing but subscription acks."""

    def __init__(self):
        self.sent = []

    async def send(self, payload):
        self.sent.append(json.loads(payload))

    async def recv(self):
        await asyncio.sleep(0.01)
        return json.dumps({"channel": "subscriptionResponse", "data": {}})


@pytest.mark.integration
def test_real_market_worker_closes_zombie_socket_and_records_disconnect(
    engine, market_sandbox, monkeypatch
):
    connects = []

    @asynccontextmanager
    async def fake_connect(*_args, **_kwargs):
        connects.append(datetime.now(UTC))
        yield ZombieSocket()

    published = []
    original_publish = public_market_worker.publish_state

    def recording_publish(*args, **kwargs):
        published.append(args[3])
        return original_publish(*args, **kwargs)

    monkeypatch.setattr(public_market_worker, "connect", fake_connect)
    monkeypatch.setattr(public_market_worker, "publish_state", recording_publish)
    monkeypatch.setattr(public_market_worker, "HEARTBEAT_SECONDS", 0.05)
    monkeypatch.setattr(public_market_worker, "STALE_SECONDS", 0.3)

    lock = engine.connect()
    try:
        pid = lock.execute(text("SELECT pg_backend_pid()")).scalar_one()

        async def scenario():
            stop = asyncio.Event()

            async def stopper():
                while published.count("DEGRADED") < 2:
                    await asyncio.sleep(0.02)
                stop.set()

            await asyncio.wait_for(
                asyncio.gather(
                    public_market_worker.monitor(engine, lock, pid, stop),
                    stopper(),
                ),
                timeout=20,
            )

        asyncio.run(scenario())
    finally:
        lock.close()
    # The open socket never delivered data, so it was never CONNECTED and
    # the worker tore it down and reconnected.
    assert "CONNECTED" not in published
    assert published.count("DEGRADED") >= 2
    assert len(connects) >= 2
    with engine.connect() as connection:
        row = connection.execute(text(
            "SELECT socket_state, last_disconnected_at, disconnect_count, "
            "last_message_at FROM market_feed_freshness WHERE feed_key = :k"
        ), {"k": FEED_KEY}).mappings().one()
        error = connection.execute(text(
            "SELECT last_error FROM system_connections "
            "WHERE id = 'hyperliquid_websocket'"
        )).scalar_one()
    assert row["socket_state"] in ("DEGRADED", "CONNECTING")
    assert row["last_disconnected_at"] is not None
    assert row["disconnect_count"] >= 2
    assert row["last_message_at"] is None
    assert error == "TimeoutError"


@pytest.mark.integration
def test_market_publish_tracks_connect_and_disconnect_events(
    engine, market_sandbox
):
    lock = engine.connect()
    try:
        pid = lock.execute(text("SELECT pg_backend_pid()")).scalar_one()
        stamp = datetime.now(UTC)
        publish = public_market_worker.publish_state
        publish(engine, lock, pid, "CONNECTING", 0, None)
        publish(engine, lock, pid, "CONNECTED", 1, stamp)
        publish(engine, lock, pid, "CONNECTED", 2, stamp)
        publish(engine, lock, pid, "DEGRADED", 2, stamp, error="TimeoutError")
        publish(engine, lock, pid, "DEGRADED", 2, stamp, error="TimeoutError")
        publish(engine, lock, pid, "CONNECTING", 2, stamp)
        publish(engine, lock, pid, "CONNECTED", 3, stamp)
        with engine.connect() as connection:
            row = connection.execute(text(
                "SELECT last_connected_at, last_disconnected_at, disconnect_count "
                "FROM market_feed_freshness WHERE feed_key = :k"
            ), {"k": FEED_KEY}).mappings().one()
    finally:
        lock.close()
    assert row["disconnect_count"] == 1  # repeated DEGRADED is one event
    assert row["last_connected_at"] > row["last_disconnected_at"]


@pytest.mark.integration
def test_disconnect_and_reconnect_requires_reconciliation(tx):
    t0 = datetime.now(UTC)
    set_market(tx, t0, connected_age=100)
    evaluate(tx, t0)
    assert signal(tx, MARKET_DATA_FEED, FEED_KEY)["state"] == LIVE

    t1 = t0 + timedelta(seconds=10)
    set_market(tx, t1, socket="DEGRADED", message_age=9, connected_age=110,
               disconnected_age=1, disconnects=1)
    evaluate(tx, t1)
    assert signal(tx, MARKET_DATA_FEED, FEED_KEY)["state"] == DISCONNECTED

    t2 = t1 + timedelta(seconds=10)
    set_market(tx, t2, socket="CONNECTING", message_age=19, connected_age=120,
               disconnected_age=11, disconnects=1)
    evaluate(tx, t2)
    assert signal(tx, MARKET_DATA_FEED, FEED_KEY)["state"] == RECONNECTING

    # Reconnected, but the latest frame predates the reconnect: no
    # full snapshot after reconnect yet.
    t3 = t2 + timedelta(seconds=10)
    set_market(tx, t3, socket="CONNECTED", message_age=2, connected_age=1,
               disconnected_age=21, disconnects=1)
    evaluate(tx, t3)
    assert signal(tx, MARKET_DATA_FEED, FEED_KEY)["state"] == SIG_RECONCILING

    t4 = t3 + timedelta(seconds=10)
    set_market(tx, t4, socket="CONNECTED", message_age=1, connected_age=11,
               disconnected_age=31, disconnects=1)
    evaluate(tx, t4)
    assert signal(tx, MARKET_DATA_FEED, FEED_KEY)["state"] == RECOVERED

    t5 = t4 + timedelta(seconds=10)
    set_market(tx, t5, socket="CONNECTED", message_age=1, connected_age=21,
               disconnected_age=41, disconnects=1)
    evaluate(tx, t5)
    assert signal(tx, MARKET_DATA_FEED, FEED_KEY)["state"] == LIVE
    assert transitions(tx, MARKET_DATA_FEED, FEED_KEY) == [
        (None, LIVE), (LIVE, DISCONNECTED), (DISCONNECTED, RECONNECTING),
        (RECONNECTING, SIG_RECONCILING), (SIG_RECONCILING, RECOVERED),
        (RECOVERED, LIVE),
    ]
    key = signal_incident_key(MARKET_DATA_FEED, FEED_KEY)
    rows = incidents(tx, key)
    assert len(rows) == 1
    assert rows[0]["lifecycle_status"] == "RESOLVED"


@pytest.mark.integration
def test_fast_reconnect_between_evaluations_is_still_an_outage(tx):
    t0 = datetime.now(UTC)
    set_market(tx, t0, connected_age=100)
    evaluate(tx, t0)
    # Disconnected and reconnected within one evaluation interval; the
    # current evidence alone looks perfect.
    t1 = t0 + timedelta(seconds=10)
    set_market(tx, t1, socket="CONNECTED", message_age=1, connected_age=3,
               disconnected_age=5, disconnects=1)
    evaluate(tx, t1)
    row = signal(tx, MARKET_DATA_FEED, FEED_KEY)
    assert row["state"] == SIG_RECONCILING
    assert row["outage_started_at"] is not None


@pytest.mark.integration
def test_wallet_never_recovered_before_reconciliation(tx):
    wallet, _ = add_monitored_wallet(tx)
    t0 = datetime.now(UTC)
    set_market(tx, t0)
    set_wallet(tx, wallet, t0)
    evaluate(tx, t0)
    assert signal(tx, SOURCE_USER_FEED, wallet)["state"] == LIVE

    # Public reads fail: the worker retries (RECONNECTING), then gives up
    # long enough that nobody retries (DISCONNECTED).
    t1 = t0 + timedelta(seconds=10)
    set_wallet(tx, wallet, t1, success_age=12, attempt_age=1,
               status="FETCH_FAILED", failure_age=1, failures=1, recon_age=12)
    evaluate(tx, t1)
    assert signal(tx, SOURCE_USER_FEED, wallet)["state"] == RECONNECTING
    t2 = t1 + timedelta(seconds=90)
    set_wallet(tx, wallet, t2, success_age=102, attempt_age=80,
               status="FETCH_FAILED", failure_age=80, failures=3, recon_age=102)
    evaluate(tx, t2)
    assert signal(tx, SOURCE_USER_FEED, wallet)["state"] == DISCONNECTED

    # Reads work again but the fill backfill is unavailable.
    t3 = t2 + timedelta(seconds=10)
    set_wallet(tx, wallet, t3, success_age=1, status="RECONCILIATION_UNAVAILABLE",
               failure_age=90, recon="UNAVAILABLE", recon_age=1,
               method="FILL_BACKFILL")
    evaluate(tx, t3)
    assert signal(tx, SOURCE_USER_FEED, wallet)["state"] == BACKFILLING

    # A VERIFIED check that predates the recovery start is not accepted.
    t4 = t3 + timedelta(seconds=10)
    recovery_started = signal(tx, SOURCE_USER_FEED, wallet)["recovery_started_at"]
    stale_check_age = (t4 - recovery_started).total_seconds() + 1
    set_wallet(tx, wallet, t4, success_age=1, failure_age=100,
               recon_age=stale_check_age, method="FILL_BACKFILL")
    evaluate(tx, t4)
    assert signal(tx, SOURCE_USER_FEED, wallet)["state"] == SIG_RECONCILING

    t5 = t4 + timedelta(seconds=10)
    set_wallet(tx, wallet, t5, success_age=1, failure_age=110, recon_age=1,
               method="FILL_BACKFILL")
    evaluate(tx, t5)
    assert signal(tx, SOURCE_USER_FEED, wallet)["state"] == RECOVERED
    history = [to for _, to in transitions(tx, SOURCE_USER_FEED, wallet)]
    assert history.index(RECOVERED) > history.index(SIG_RECONCILING)
    assert history.index(RECOVERED) > history.index(BACKFILLING)


def test_transition_function_never_recovers_without_convergence():
    rng = random.Random(1207)
    base = datetime(2026, 12, 1, tzinfo=UTC)
    transports = ("CONNECTED", "CONNECTING", "DISCONNECTED")
    freshness = ("FRESH", "WARNING", "CRITICAL", "UNVERIFIED")
    recon = ("VERIFIED", "MISMATCH", "UNAVAILABLE", "STALE", "UNVERIFIED")
    for _ in range(300):
        prev = None
        now = base
        for _ in range(25):
            now = now + timedelta(seconds=rng.choice((5, 10, 30, 200)))
            reconciled_at = now - timedelta(seconds=rng.choice((0, 5, 50, 500)))
            obs = SignalObservation(
                transport=rng.choice(transports),
                freshness=rng.choice(freshness),
                reconciliation=rng.choice(recon),
                reconciled_at=reconciled_at,
                backfill_pending=rng.random() < 0.1,
                interruption_at=now - timedelta(seconds=rng.choice((1, 1000))),
            )
            record = next_signal_state(prev, obs, now, evaluator_gap_seconds=120)
            assert record.state in SIGNAL_STATES
            if record.state == RECOVERED:
                assert obs.reconciliation == "VERIFIED"
                assert obs.transport == "CONNECTED" and obs.freshness == "FRESH"
                assert record.outage_started_at is not None
                assert reconciled_at >= record.recovery_started_at
                assert reconciled_at >= record.outage_started_at
            if record.state == LIVE and prev is not None and (
                prev.state not in (LIVE, RECOVERED, SUSPECTED_STALE)
            ):
                pytest.fail(f"{prev.state} jumped straight to LIVE")
            prev = record


@pytest.mark.integration
def test_database_rejects_recovered_without_outage(tx):
    now = datetime.now(UTC)
    with pytest.raises(IntegrityError):
        with tx.begin_nested():
            tx.execute(text("""
                INSERT INTO signal_states
                    (feed_class, subject_key, state, entered_at, evaluated_at)
                VALUES ('MARKET_DATA_FEED', 'x', 'RECOVERED', :n, :n)
            """), {"n": now})


@pytest.mark.integration
def test_duplicate_incidents_suppressed_and_transitions_deduplicated(tx):
    wallet, _ = add_monitored_wallet(tx)
    t = datetime.now(UTC)
    set_market(tx, t)
    set_wallet(tx, wallet, t)
    evaluate(tx, t)
    key = signal_incident_key(SOURCE_USER_FEED, wallet)
    # Flap between RECONNECTING and DISCONNECTED, with repeated
    # evaluations in the same state in between.
    for step in range(6):
        t = t + timedelta(seconds=30)
        set_market(tx, t)
        if step % 2 == 0:
            set_wallet(tx, wallet, t, success_age=200, attempt_age=1,
                       status="FETCH_FAILED", failure_age=1, failures=step + 1,
                       recon_age=200)
        else:
            set_wallet(tx, wallet, t, success_age=200, attempt_age=100,
                       status="FETCH_FAILED", failure_age=100, failures=step + 1,
                       recon_age=200)
        evaluate(tx, t)
        evaluate(tx, t + timedelta(seconds=1))
        t = t + timedelta(seconds=1)
    rows = incidents(tx, key)
    assert len(rows) == 1, "one incident identity per outage"
    assert rows[0]["lifecycle_status"] == "OPEN"
    assert rows[0]["occurrence_count"] == 6
    states = [to for _, to in transitions(tx, SOURCE_USER_FEED, wallet)]
    assert states == [LIVE] + [RECONNECTING, DISCONNECTED] * 3
    # Recovery resolves it; a later outage opens a new incident.
    t = t + timedelta(seconds=10)
    set_market(tx, t)
    set_wallet(tx, wallet, t, success_age=1, failure_age=20, recon_age=1)
    evaluate(tx, t)  # RECONCILING (verified check predates recovery start)
    t = t + timedelta(seconds=10)
    set_market(tx, t)
    set_wallet(tx, wallet, t, success_age=1, failure_age=30, recon_age=1)
    evaluate(tx, t)
    assert signal(tx, SOURCE_USER_FEED, wallet)["state"] == RECOVERED
    assert [r["lifecycle_status"] for r in incidents(tx, key)] == ["RESOLVED"]
    t = t + timedelta(seconds=10)
    set_market(tx, t)
    set_wallet(tx, wallet, t, success_age=90, attempt_age=80,
               status="FETCH_FAILED", failure_age=80, failures=1, recon_age=90)
    evaluate(tx, t)
    assert [r["lifecycle_status"] for r in incidents(tx, key)] == [
        "RESOLVED", "OPEN"
    ]


@pytest.mark.integration
def test_worker_restart_gap_requires_reconciliation(tx):
    wallet, _ = add_monitored_wallet(tx)
    t0 = datetime.now(UTC) - timedelta(minutes=10)
    set_market(tx, t0)
    set_wallet(tx, wallet, t0)
    evaluate(tx, t0)
    assert signal(tx, SOURCE_USER_FEED, wallet)["state"] == LIVE
    # Worker down for 10 minutes; the restarted worker immediately writes
    # fresh evidence. Without the restart memory this would look LIVE.
    t1 = t0 + timedelta(minutes=10)
    set_market(tx, t1)
    set_wallet(tx, wallet, t1, success_age=1, recon_age=1)
    evaluate(tx, t1)
    row = signal(tx, SOURCE_USER_FEED, wallet)
    assert row["state"] == SIG_RECONCILING
    assert row["reason"] == "evaluator_gap"
    assert signal(tx, MARKET_DATA_FEED, FEED_KEY)["state"] == SIG_RECONCILING
    t2 = t1 + timedelta(seconds=10)
    set_market(tx, t2)
    set_wallet(tx, wallet, t2, success_age=1, recon_age=1)
    evaluate(tx, t2)
    assert signal(tx, SOURCE_USER_FEED, wallet)["state"] == RECOVERED
    assert signal(tx, MARKET_DATA_FEED, FEED_KEY)["state"] == RECOVERED


@pytest.mark.integration
def test_worker_producers_evaluate_signals_and_persist_rate_limit(
    engine, monkeypatch
):
    """run_evidence_producers (the real worker hook) never raises and
    writes signal and rate-limit evidence."""
    monkeypatch.delenv("HYPERLIQUID_INFO_MAX_REQUESTS_PER_MINUTE", raising=False)
    factory = create_session_factory(engine)
    try:
        outcome = position_monitor_worker.run_evidence_producers(
            engine, factory, thresholds=T,
            schedule={"clock": 1e18, "asset_risk": 1e18}, now=0,
        )
        assert "signal_states" in outcome
        assert outcome["rate_limit"]["limit_known"] is False
        with engine.connect() as connection:
            evidence = rate_limit_evidence(connection)
        assert evidence["status"] == "LIMIT_UNKNOWN"
    finally:
        with engine.begin() as connection:
            connection.execute(text("DELETE FROM signal_states"))
            connection.execute(text("DELETE FROM provider_rate_limit_status"))


# ---------------------------------------------------------------------------
# Task 3 - rate-limit priorities
# ---------------------------------------------------------------------------


def test_priority_classes_match_policy():
    assert WORK_CLASS_PRIORITY["CURRENT_STATE_CONFIRMATION"] == 0
    assert WORK_CLASS_PRIORITY["RECONCILIATION"] == 0
    assert WORK_CLASS_PRIORITY["RECOVERY"] == 0
    assert WORK_CLASS_PRIORITY["SOURCE_MONITORING"] == 1
    assert WORK_CLASS_PRIORITY["WATCHLIST_SUBSCRIPTION"] == 1
    assert WORK_CLASS_PRIORITY["MARKET_DATA"] == 2
    assert WORK_CLASS_PRIORITY["ASSET_RISK_REFRESH"] == 2
    assert WORK_CLASS_PRIORITY["NANSEN_DISCOVERY"] == 3
    assert WORK_CLASS_PRIORITY["CHARTS_ANALYTICS"] == 3
    assert WORK_CLASS_PRIORITY["UNCLASSIFIED"] == 3


def test_unknown_limit_fails_closed_for_every_priority():
    limiter = ProviderRateLimiter("example", None)
    for work_class in WORK_CLASS_PRIORITY:
        decision = limiter.try_acquire(work_class)
        assert decision.allowed is False
        assert decision.reason == "limit_unknown_fail_closed"


def test_low_priority_cannot_starve_recovery():
    clock = [0.0]
    limiter = ProviderRateLimiter("example", 100, clock=lambda: clock[0])
    # P3 and P2 stop at their ceilings.
    assert sum(limiter.try_acquire("NANSEN_DISCOVERY").allowed
               for _ in range(100)) == 25
    assert sum(limiter.try_acquire("ASSET_RISK_REFRESH").allowed
               for _ in range(100)) == 25  # up to 50 % of the window in total
    assert sum(limiter.try_acquire("SOURCE_MONITORING").allowed
               for _ in range(100)) == 25  # up to 75 %
    # The protected quarter is still available to P0.
    assert sum(limiter.try_acquire("RECONCILIATION").allowed
               for _ in range(100)) == 25
    assert limiter.try_acquire("RECOVERY").allowed is False
    # A recent P0 denial pauses P2/P3 for the rest of the window.
    clock[0] = 30.0
    assert limiter.try_acquire("MARKET_DATA").reason == "paused_for_recovery"
    assert limiter.try_acquire("NANSEN_DISCOVERY").reason == "paused_for_recovery"
    clock[0] = 61.0
    assert limiter.try_acquire("CURRENT_STATE_CONFIRMATION").allowed is True
    assert limiter.try_acquire("SOURCE_MONITORING").allowed is True
    assert limiter.try_acquire("MARKET_DATA").allowed is True


def test_active_recovery_pauses_p2_p3_and_throttle_pauses_all():
    clock = [0.0]
    limiter = ProviderRateLimiter("example", 100, clock=lambda: clock[0])
    limiter.set_recovery_active(True)
    assert limiter.try_acquire("NANSEN_DISCOVERY").reason == "paused_for_recovery"
    assert limiter.try_acquire("ASSET_RISK_REFRESH").reason == "paused_for_recovery"
    assert limiter.try_acquire("WATCHLIST_SUBSCRIPTION").allowed
    assert limiter.try_acquire("RECONCILIATION").allowed
    limiter.set_recovery_active(False)
    limiter.note_throttle(5)
    assert limiter.try_acquire("RECONCILIATION").reason == "provider_throttled"
    clock[0] = 6.0
    assert limiter.try_acquire("RECONCILIATION").allowed


def test_hyperliquid_requests_fail_closed_without_declared_limit(monkeypatch):
    monkeypatch.delenv("HYPERLIQUID_INFO_MAX_REQUESTS_PER_MINUTE", raising=False)

    def network_forbidden(*_args, **_kwargs):
        raise AssertionError("no request may leave without admission")

    monkeypatch.setattr(hyperliquid_account_state, "urlopen", network_forbidden)
    with request_priority(RECONCILIATION):
        with pytest.raises(RateLimitDenied) as denied:
            hyperliquid_account_state.post_info_request({"type": "meta"})
    assert denied.value.reason == "limit_unknown_fail_closed"
    assert isinstance(denied.value, RuntimeError)  # worker records a failure


def test_hyperliquid_429_throttles_every_priority(monkeypatch):
    from urllib.error import HTTPError

    monkeypatch.setenv("HYPERLIQUID_INFO_MAX_REQUESTS_PER_MINUTE", "100")

    def throttled(*_args, **_kwargs):
        raise HTTPError(hyperliquid_account_state.INFO_URL, 429, "Too Many",
                        {"Retry-After": "30"}, None)

    monkeypatch.setattr(hyperliquid_account_state, "urlopen", throttled)
    with request_priority(SOURCE_MONITORING):
        with pytest.raises(RuntimeError, match="HTTP 429"):
            hyperliquid_account_state.post_info_request({"type": "meta"})
    with request_priority(CURRENT_STATE_CONFIRMATION):
        with pytest.raises(RateLimitDenied, match="provider_throttled"):
            hyperliquid_account_state.post_info_request({"type": "meta"})


def test_request_priority_rejects_unknown_class():
    with pytest.raises(ValueError):
        with request_priority("SOMETHING_NEW"):
            pass


@pytest.mark.integration
def test_rate_limit_evidence_states(tx, monkeypatch):
    now = datetime.now(UTC)
    assert rate_limit_evidence(tx, now=now)["status"] == "UNVERIFIED"
    monkeypatch.delenv("HYPERLIQUID_INFO_MAX_REQUESTS_PER_MINUTE", raising=False)
    persist_rate_limit_status(tx, HYPERLIQUID_INFO, producer="test", now=now)
    assert rate_limit_evidence(tx, now=now)["status"] == "LIMIT_UNKNOWN"
    monkeypatch.setenv("HYPERLIQUID_INFO_MAX_REQUESTS_PER_MINUTE", "10")
    persist_rate_limit_status(tx, HYPERLIQUID_INFO, producer="test", now=now)
    assert rate_limit_evidence(tx, now=now)["status"] == "OK"
    assert rate_limit_evidence(
        tx, now=now + timedelta(seconds=500))["status"] == "STALE"
    limiter = get_limiter(HYPERLIQUID_INFO)
    for _ in range(11):
        limiter.try_acquire("RECOVERY")
    persist_rate_limit_status(tx, HYPERLIQUID_INFO, producer="test", now=now)
    assert rate_limit_evidence(tx, now=now)["status"] == "P0_STARVED"
    limiter.note_throttle(30)
    persist_rate_limit_status(tx, HYPERLIQUID_INFO, producer="test", now=now)
    assert rate_limit_evidence(tx, now=now)["status"] == "THROTTLED"


@pytest.mark.integration
def test_snapshot_priority_follows_signal_state(engine):
    factory = create_session_factory(engine)
    wallet = "0x" + "ab" * 20
    now = datetime.now(UTC)
    with engine.begin() as connection:
        connection.execute(text("""
            INSERT INTO signal_states (feed_class, subject_key, state,
                                       entered_at, evaluated_at,
                                       outage_started_at)
            VALUES ('SOURCE_USER_FEED', :w, 'DISCONNECTED', :n, :n, :n)
        """), {"w": wallet, "n": now})
    try:
        assert position_monitor_worker.snapshot_work_class(factory, wallet) == (
            CURRENT_STATE_CONFIRMATION
        )
        assert position_monitor_worker.snapshot_work_class(
            factory, "0x" + "cd" * 20
        ) == SOURCE_MONITORING
    finally:
        with engine.begin() as connection:
            connection.execute(text(
                "DELETE FROM signal_states WHERE subject_key = :w"
            ), {"w": wallet})


@pytest.mark.integration
def test_nansen_discovery_fails_closed_and_preserves_credit_budget(
    engine, migrated_postgres
):
    factory = create_session_factory(engine)
    env = {
        "ENABLE_NANSEN_DISCOVERY": "true",
        "NANSEN_BUDGET_MANUALLY_CONFIRMED": "true",
        "NANSEN_DISCOVERY_CREDITS_PER_CALL": "5",
        "NANSEN_DISCOVERY_MAX_DAILY_CREDITS": "1000",
        "NANSEN_DISCOVERY_PAGE_SIZE": "40",
        "NANSEN_API_KEY": "test-key-never-sent",
    }
    calls = []

    def reader(*args):
        calls.append(args)
        return [], True

    with engine.connect() as connection:
        before = connection.execute(text(
            "SELECT count(*) FROM trader_discovery_refreshes")).scalar_one()
    far_future = datetime.now(UTC) + timedelta(days=3650)
    result = discovery.run_discovery_once(
        engine, factory, environ=env, page_reader=reader, now=far_future
    )
    assert result["result"] == "SKIPPED_RATE_LIMIT"
    assert result["priority"] == "P3"
    assert calls == []
    with engine.connect() as connection:
        after = connection.execute(text(
            "SELECT count(*) FROM trader_discovery_refreshes")).scalar_one()
    assert after == before, "no credits reserved when admission is denied"
    # Credit budget checks still run first and are unchanged.
    tight = {**env, "NANSEN_DISCOVERY_MAX_DAILY_CREDITS": "1",
             "NANSEN_MAX_REQUESTS_PER_MINUTE": "600"}
    assert discovery.run_discovery_once(
        engine, factory, environ=tight, page_reader=reader
    )["result"] == "SKIPPED_BUDGET"
    assert NANSEN in rate_limit_priority.PROVIDERS
    assert WORK_CLASS_PRIORITY[NANSEN_DISCOVERY] == 3


# ---------------------------------------------------------------------------
# Task 4 - reconciliation vocabulary
# ---------------------------------------------------------------------------


def test_reconciliation_vocabulary_mapping():
    def m(classified, method=None, review=False, signal=None):
        return classify_reconciliation_state(
            classified, method=method, review_flagged=review, signal_state=signal
        )

    assert m("VERIFIED", "CONTINUOUS_SNAPSHOT") == CONSISTENT
    assert m("VERIFIED", "FILL_BACKFILL") == RECONCILED
    assert m("VERIFIED", "OPERATOR_REVIEWED") == RECONCILED
    assert m("VERIFIED", "CONTINUOUS_SNAPSHOT", signal="RECOVERED") == RECONCILED
    assert m("MISMATCH") == MISMATCH_DETECTED
    assert m("MISMATCH", review=True) == REQUIRES_REVIEW
    for pending in ("UNAVAILABLE", "STALE", "UNVERIFIED"):
        # Never RECONCILED / CONSISTENT without fresh verified convergence.
        assert m(pending, "FILL_BACKFILL", signal="RECOVERED") == RECONCILING
    assert set(RECONCILIATION_STATES) == {
        CONSISTENT, MISMATCH_DETECTED, RECONCILING, RECONCILED, REQUIRES_REVIEW
    }


@pytest.mark.integration
def test_reconciliation_vocabulary_exposed_in_health(tx, lock_pid, monkeypatch):
    now, wallet = seed_ready(tx, lock_pid, monkeypatch)
    evidence = global_health_evidence(tx, feed_status="VERIFIED", now=now)
    assert evidence["reconciliation_state"] == CONSISTENT
    # Internal database semantics stay as they were.
    internal = tx.execute(text(
        "SELECT reconciliation_status FROM wallet_source_evidence "
        "WHERE wallet_address = :w"), {"w": wallet}).scalar_one()
    assert internal == "VERIFIED"

    set_wallet_evidence(tx, wallet, now, reconciliation="UNAVAILABLE")
    evidence = global_health_evidence(tx, feed_status="VERIFIED", now=now)
    assert evidence["reconciliation_state"] == RECONCILING

    set_wallet_evidence(tx, wallet, now, reconciliation="VERIFIED",
                        reconciliation_age=500)
    evidence = global_health_evidence(tx, feed_status="VERIFIED", now=now)
    assert evidence["reconciliation_state"] == RECONCILING  # stale

    set_wallet_evidence(tx, wallet, now, reconciliation="MISMATCH")
    evidence = global_health_evidence(tx, feed_status="VERIFIED", now=now)
    assert evidence["reconciliation_state"] == MISMATCH_DETECTED
    tx.execute(text("""
        INSERT INTO service_incidents
            (incident_id, incident_key, service, incident_type, severity,
             lifecycle_status, first_detected_at, last_observed_at,
             occurrence_count, evidence, created_at, updated_at)
        VALUES (gen_random_uuid(), :key, 'hyperliquid_info', :type, 'CRITICAL',
                'REQUIRES_REVIEW', now(), now(), 1, '{}'::jsonb, now(), now())
    """), {"key": f"hyperliquid_info:RECONCILIATION_MISMATCH_{wallet}",
           "type": f"RECONCILIATION_MISMATCH_{wallet}"})
    evidence = global_health_evidence(tx, feed_status="VERIFIED", now=now)
    assert evidence["reconciliation_state"] == REQUIRES_REVIEW
    assert evidence["state"] == "REQUIRES_REVIEW"


# ---------------------------------------------------------------------------
# Task 5 - execution readiness
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_foundation_ready_only_with_all_evidence_and_trading_disabled(
    tx, lock_pid, monkeypatch
):
    now, _ = seed_ready(tx, lock_pid, monkeypatch)
    evidence = global_health_evidence(tx, feed_status="VERIFIED", now=now)
    assert evidence["state"] == "HEALTHY", evidence["reasons"]
    assert evidence["execution_readiness_state"] == FOUNDATION_READY
    detail = evidence["execution_readiness_detail"]
    assert detail["components"]["order_execution"] == NOT_APPLICABLE_DAY_1
    assert detail["components"]["user_account_feed"] == NOT_APPLICABLE_DAY_1
    assert detail["trading"] == "disabled"
    assert detail["execution"] == "DISABLED"
    assert evidence["execution"] == "DISABLED"


@pytest.mark.integration
@pytest.mark.parametrize("defect, expected", [
    ("rate_limit_unknown", BLOCKED_RATE_LIMIT),
    ("clock_warning", BLOCKED_CLOCK_HEALTH),
    ("asset_risk_stale", BLOCKED_ASSET_RISK),
    ("reconciliation_unavailable", BLOCKED_RECONCILIATION),
    ("zombie_feed", BLOCKED_STALE_SIGNAL),
    ("market_worker_heartbeat_missing", BLOCKED_STALE_SIGNAL),
    ("stored_signal_reconciling", BLOCKED_STALE_SIGNAL),
    ("worker_failed", BLOCKED_SAFE_MODE),
])
def test_readiness_blockers_and_no_false_healthy(
    tx, lock_pid, monkeypatch, defect, expected
):
    now, wallet = seed_ready(tx, lock_pid, monkeypatch)
    if defect == "rate_limit_unknown":
        monkeypatch.delenv("HYPERLIQUID_INFO_MAX_REQUESTS_PER_MINUTE")
        persist_rate_limit_status(tx, HYPERLIQUID_INFO, producer="test", now=now)
    elif defect == "clock_warning":
        set_check(tx, "clock", now, status="WARNING")
    elif defect == "asset_risk_stale":
        set_check(tx, "asset_risk", now, status="AVAILABLE", age=600,
                  measurement={"observed_assets": 0})
    elif defect == "reconciliation_unavailable":
        set_wallet_evidence(tx, wallet, now, reconciliation="UNAVAILABLE")
    elif defect == "zombie_feed":
        set_market(tx, now, socket="CONNECTED", message_age=50)
    elif defect == "market_worker_heartbeat_missing":
        tx.execute(text("DELETE FROM worker_registry "
                        "WHERE id = 'public-market-primary'"))
    elif defect == "stored_signal_reconciling":
        tx.execute(text("""
            INSERT INTO signal_states (feed_class, subject_key, state,
                entered_at, evaluated_at, outage_started_at, recovery_started_at)
            VALUES ('SOURCE_USER_FEED', :w, 'RECONCILING', :n, :n, :n, :n)
        """), {"w": wallet, "n": now})
    elif defect == "worker_failed":
        tx.execute(text("UPDATE worker_registry SET state = 'FAILED' "
                        "WHERE id = 'position-monitor-primary'"))
    evidence = global_health_evidence(tx, feed_status="VERIFIED", now=now)
    readiness = evidence["execution_readiness_detail"]
    assert evidence["execution_readiness_state"] == expected, readiness["blockers"]
    assert evidence["execution_readiness_state"] != FOUNDATION_READY
    assert readiness["trading"] == "disabled"
    if defect not in ("rate_limit_unknown", "market_worker_heartbeat_missing"):
        # Health-level defects can never coexist with HEALTHY.
        assert evidence["state"] != "HEALTHY"


def test_readiness_states_vocabulary_complete():
    assert set(EXECUTION_READINESS_STATES) == {
        "NOT_APPLICABLE_DAY_1", "FOUNDATION_READY", "BLOCKED_STALE_SIGNAL",
        "BLOCKED_ASSET_RISK", "BLOCKED_SAFE_MODE", "BLOCKED_RECONCILIATION",
        "BLOCKED_RATE_LIMIT", "BLOCKED_CLOCK_HEALTH",
    }
    blocked = execution_readiness(
        global_state="HEALTHY", database_available=False, critical={},
        feed_freshness={}, signal_states={}, reconciliation={}, rate_limit={},
    )
    assert blocked["state"] == BLOCKED_SAFE_MODE


# ---------------------------------------------------------------------------
# Database unavailable and restoration (real TCP outage)
# ---------------------------------------------------------------------------


class TcpProxy:
    """A local TCP forwarder that can cut and restore database traffic."""

    def __init__(self, upstream_host: str, upstream_port: int):
        self.upstream = (upstream_host, upstream_port)
        probe = socket.socket()
        probe.bind(("127.0.0.1", 0))
        self.port = probe.getsockname()[1]
        probe.close()
        self._listener = None
        self._sockets: list[socket.socket] = []
        self._lock = threading.Lock()

    def start(self):
        listener = socket.socket()
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", self.port))
        listener.listen(16)
        self._listener = listener
        threading.Thread(target=self._accept, args=(listener,), daemon=True).start()

    def _accept(self, listener):
        while True:
            try:
                client, _ = listener.accept()
            except OSError:
                return
            try:
                upstream = socket.create_connection(self.upstream, timeout=5)
            except OSError:
                client.close()
                continue
            with self._lock:
                self._sockets += [client, upstream]
            for a, b in ((client, upstream), (upstream, client)):
                threading.Thread(target=self._pump, args=(a, b), daemon=True).start()

    @staticmethod
    def _pump(src, dst):
        try:
            while True:
                data = src.recv(65536)
                if not data:
                    break
                dst.sendall(data)
        except OSError:
            pass
        finally:
            for s in (src, dst):
                try:
                    s.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

    def stop(self):
        if self._listener is not None:
            try:
                # shutdown wakes the thread blocked in accept() on Linux.
                self._listener.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            self._listener.close()
            self._listener = None
        with self._lock:
            sockets, self._sockets = self._sockets, []
        for s in sockets:
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            s.close()


@pytest.fixture
def db_proxy(migrated_postgres):
    url = make_url(migrated_postgres.database_url)
    proxy = TcpProxy(url.host or "127.0.0.1", url.port or 5432)
    proxy.start()
    proxied = url.set(host="127.0.0.1", port=proxy.port)
    settings = migrated_postgres.model_copy(update={
        "database_url": proxied.render_as_string(hide_password=False),
        "backend_service_token": TOKEN,
    })
    yield proxy, settings
    proxy.stop()


def build_health_app(settings):
    engine = create_engine_from_settings(settings)
    application = FastAPI()
    application.state.engine = engine
    application.state.settings = settings
    application.include_router(health_router)
    return TestClient(application), engine


@pytest.mark.integration
def test_database_unavailable_then_restored(db_proxy, engine):
    proxy, settings = db_proxy
    get_settings.cache_clear()
    client, proxied_engine = build_health_app(settings)
    auth = {"Authorization": f"Bearer {TOKEN}"}
    try:
        up = client.get("/health/trading", headers=auth).json()
        assert up["database_status"] == "CONNECTED"

        proxy.stop()  # controlled outage: the database is unreachable
        ready = client.get("/health/ready")
        assert ready.status_code == 503
        assert ready.json()["database_status"] == "unreachable"
        trading = client.get("/health/trading", headers=auth).json()
        assert trading["status"] == "degraded"
        assert trading["global_health_state"] == "UNAVAILABLE"
        assert trading["execution_readiness_state"] == BLOCKED_SAFE_MODE
        assert "database_unavailable" in (
            trading["execution_readiness_blockers"][BLOCKED_SAFE_MODE]
        )
        assert trading["trading"] == "disabled"
        assert trading["execution_readiness"] == "DISABLED"
        with pytest.raises(OperationalError):
            with proxied_engine.begin() as connection:
                evaluate_and_persist_signal_states(connection, thresholds=T)
        # The worker hook never raises while the database is gone.
        outcome = position_monitor_worker.run_evidence_producers(
            proxied_engine, create_session_factory(proxied_engine), thresholds=T,
            schedule={"clock": 1e18, "asset_risk": 1e18}, now=0,
        )
        assert "signal_states" not in outcome

        proxy.start()  # restoration
        restored = client.get("/health/trading", headers=auth).json()
        assert restored["database_status"] == "CONNECTED"
        assert restored["status"] == "degraded"  # no evidence yet: never green
        assert restored["execution_readiness_state"] != FOUNDATION_READY
    finally:
        client.close()
        proxied_engine.dispose()
        get_settings.cache_clear()


@pytest.mark.integration
def test_signal_after_database_restoration_is_reconciled_first(tx):
    """Evidence gap from a database outage behaves like a restart."""
    wallet, _ = add_monitored_wallet(tx)
    t0 = datetime.now(UTC)
    set_market(tx, t0)
    set_wallet(tx, wallet, t0)
    evaluate(tx, t0)
    # Database down for 5 minutes: no evaluation could be persisted.
    t1 = t0 + timedelta(minutes=5)
    set_market(tx, t1)
    set_wallet(tx, wallet, t1)
    evaluate(tx, t1)
    assert signal(tx, SOURCE_USER_FEED, wallet)["state"] == SIG_RECONCILING
    evidence = global_health_evidence(tx, feed_status="VERIFIED", now=t1)
    assert evidence["state"] != "HEALTHY"


# ---------------------------------------------------------------------------
# Consent / revocation regression and no trading execution
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_revoked_wallet_signal_retired_and_not_monitored(tx):
    wallet, _ = add_monitored_wallet(tx)
    revoked, _ = add_monitored_wallet(tx, revoked=True)
    t0 = datetime.now(UTC)
    set_market(tx, t0)
    set_wallet(tx, wallet, t0)
    set_wallet(tx, revoked, t0)
    result = evaluate(tx, t0)
    assert signal(tx, SOURCE_USER_FEED, revoked) is None
    assert signal(tx, SOURCE_USER_FEED, wallet)["state"] == LIVE
    assert result["subjects"] == 2  # market feed + the consenting wallet
    # Revoke the consenting wallet too: its subject is retired and any
    # signal incident is closed as monitoring ended.
    t1 = t0 + timedelta(seconds=30)
    set_wallet(tx, wallet, t1, success_age=200, attempt_age=100,
               status="FETCH_FAILED", failure_age=100, failures=1, recon_age=200)
    evaluate(tx, t1)
    key = signal_incident_key(SOURCE_USER_FEED, wallet)
    assert [r["lifecycle_status"] for r in incidents(tx, key)] == ["OPEN"]
    tx.execute(text("""
        UPDATE trader_watchlist SET status = 'RELEASING',
            monitoring_authorized = false, consent_revoked_at = now()
        WHERE wallet_address = :w
    """), {"w": wallet})
    evaluate(tx, t1 + timedelta(seconds=10))
    assert signal(tx, SOURCE_USER_FEED, wallet) is None
    assert transitions(tx, SOURCE_USER_FEED, wallet)[-1][1] == "RETIRED"
    assert [r["lifecycle_status"] for r in incidents(tx, key)] == ["RESOLVED"]
    freshness = collect_feed_freshness(tx, now=t1, thresholds=T)
    assert freshness["SOURCE_USER_FEED"]["subjects"] == 0


def test_no_trading_execution_paths_exist():
    root = pathlib.Path(__file__).resolve().parents[1] / "app"
    forbidden = re.compile(
        r"api\.hyperliquid\.xyz/exchange|eth_account|private_key|"
        r"sign_l1_action|place_order|\"type\":\s*\"order\"",
        re.IGNORECASE,
    )
    offenders = [
        str(path.relative_to(root))
        for path in root.rglob("*.py")
        if forbidden.search(path.read_text())
    ]
    assert offenders == []


def test_readiness_never_enables_trading():
    ready = execution_readiness(
        global_state="HEALTHY", database_available=True,
        critical={k: "VERIFIED" for k in (
            "clock", "reconciliation", "market_feed", "source_state",
            "position_worker", "watchdog", "asset_risk")},
        feed_freshness={fc: {"health_status": "FRESH"} for fc in FEED_CLASSES[:-1]},
        signal_states={MARKET_DATA_FEED: {"all_live_or_recovered": True},
                       SOURCE_USER_FEED: {"all_live_or_recovered": True}},
        reconciliation={"state": CONSISTENT},
        rate_limit={"status": "OK", "provider": HYPERLIQUID_INFO},
    )
    assert ready["state"] == FOUNDATION_READY
    assert ready["trading"] == "disabled"
    assert ready["execution"] == "DISABLED"
    assert ready["informational_only"] is True
