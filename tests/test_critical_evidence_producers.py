"""Day-1 critical evidence producers against PostgreSQL.

Covers source state, reconciliation, clock and asset-risk evidence and their
Global Health integration. Health-level scenarios run in ONE rolled-back
transaction; worker-level scenarios use uniquely named rows that are deleted
afterwards. Hyperliquid reads are always injected or mocked.

Synthetic evidence only. NO TRADING. NO SIGNING. NO ORDERS.
"""

from __future__ import annotations

import pathlib
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import delete, select, text

from app.db.session import create_engine_from_settings, create_session_factory
from app.models.asset_registry import AssetRegistry
from app.models.trader_candidate import TraderCandidate
from app.models.trader_position_event import TraderPositionEvent
from app.models.trader_position_monitor_state import TraderPositionMonitorState
from app.models.trader_position_snapshot import TraderPositionSnapshot
from app.models.trader_watchlist import TraderWatchlist
from app.services import clock_health
from app.services.asset_risk_health import run_asset_risk_check
from app.services.critical_evidence import (
    EvidenceThresholds,
    collect_critical_evidence,
    copy_risk_gate,
    load_thresholds,
)
from app.services.hyperliquid_account_state import AccountSnapshot, PublicPosition
from app.services.position_reconciliation import (
    incident_type_for,
    resolve_reconciliation_review,
)
from app.services.service_incidents import global_health_evidence
from app.services.trader_watchlist_service import release_monitoring
from app.workers import position_monitor_worker as worker
from tests.evidence_helpers import (
    LOCK_KEY,
    add_monitored_wallet,
    add_position,
    add_registry_asset,
    neutralize_shared_state,
    random_wallet,
    seed_all_verified,
    seed_verified_foundation,
    set_category_coverage,
    set_check,
    set_feed,
    set_wallet_evidence,
)

CONSENT_AT = datetime(2026, 1, 1, tzinfo=UTC)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def engine(migrated_postgres):
    engine = create_engine_from_settings(migrated_postgres)
    yield engine
    engine.dispose()


@pytest.fixture
def factory(engine):
    return create_session_factory(engine)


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


@pytest.fixture
def scenario(engine, lock_pid):
    """Rolled-back transaction with a verified foundation and no evidence."""
    connection = engine.connect()
    transaction = connection.begin()
    try:
        neutralize_shared_state(connection)
        seed_verified_foundation(connection, lock_pid, datetime.now(UTC))
        yield connection
    finally:
        transaction.rollback()
        connection.close()


@pytest.fixture
def monitored(factory):
    """Committed, uniquely named ACTIVE + consented wallets; cleaned up."""
    wallets: list[str] = []

    def add(*, status: str = "ACTIVE") -> tuple[str, str]:
        owner = f"evidence-worker-{uuid4().hex}"
        wallet = random_wallet()
        with factory.begin() as session:
            candidate = TraderCandidate(
                wallet_address=wallet,
                source="evidence_test",
                display_label="Evidence test",
            )
            session.add(candidate)
            session.flush()
            session.add(TraderWatchlist(
                owner_id=owner,
                trader_candidate_id=candidate.id,
                wallet_address=wallet,
                status=status,
                slot_number=1,
                monitoring_authorized=True,
                consent_granted_at=CONSENT_AT,
            ))
        wallets.append(wallet)
        return owner, wallet

    yield add

    if wallets:
        with factory.begin() as session:
            session.execute(text(
                "DELETE FROM wallet_source_evidence "
                "WHERE wallet_address = ANY(:w)"), {"w": wallets})
            session.execute(text(
                "DELETE FROM service_incidents WHERE incident_key = ANY(:k)"),
                {"k": [f"hyperliquid_info:{incident_type_for(w)}"
                       for w in wallets]})
            session.execute(delete(TraderCandidate).where(
                TraderCandidate.wallet_address.in_(wallets)))


@pytest.fixture
def clean_checks(engine):
    """Remove producer check rows written by a committed producer test."""
    yield
    with engine.begin() as connection:
        connection.execute(text("DELETE FROM critical_evidence_checks"))
        connection.execute(text(
            "UPDATE service_incidents SET lifecycle_status = 'RESOLVED', "
            "resolved_at = now() WHERE service = 'backend' "
            "AND incident_type LIKE 'CLOCK_%' "
            "AND lifecycle_status <> 'RESOLVED'"))


def snapshot(wallet, positions, *, at=None):
    at = at or datetime.now(UTC)
    return AccountSnapshot(
        wallet=wallet,
        positions=tuple(
            PublicPosition(asset, side, Decimal(size), Decimal(price))
            for asset, side, size, price in positions
        ),
        source_time_ms=int(at.timestamp() * 1000),
        observed_at=at,
    )


def seed_checkpoint(factory, wallet, positions, at):
    """Durable baseline as left by a previous worker run (before restart)."""
    with factory.begin() as session:
        candidate = session.execute(
            select(TraderCandidate).where(TraderCandidate.wallet_address == wallet)
        ).scalar_one()
        for asset, side, size, price in positions:
            session.add(TraderPositionSnapshot(
                trader_candidate_id=candidate.id, wallet_address=wallet,
                asset=asset, side=side, size=Decimal(size),
                entry_price=Decimal(price), source="hyperliquid",
                observed_at=at,
            ))
        session.add(TraderPositionMonitorState(
            trader_candidate_id=candidate.id, wallet_address=wallet,
            baseline_initialized=True, last_observed_at=at,
            last_source_event_at=at, last_snapshot_at=at, state_version=1,
            state_hash="pre-restart", processing_status="OBSERVED",
        ))


def evidence_row(engine, wallet):
    with engine.connect() as connection:
        return connection.execute(text(
            "SELECT * FROM wallet_source_evidence WHERE wallet_address = :w"
        ), {"w": wallet}).mappings().first()


def events(factory, wallet):
    with factory() as session:
        return session.execute(
            select(TraderPositionEvent)
            .where(TraderPositionEvent.wallet_address == wallet)
            .order_by(TraderPositionEvent.asset, TraderPositionEvent.created_at)
        ).scalars().all()


def fill(identity, asset, side, size, price, at):
    return {"identity": identity, "asset": asset, "side": side,
            "size": Decimal(size), "price": Decimal(price), "timestamp": at,
            "raw": {"tid": identity}}


def observe(factory, owner, wallet, monkeypatch, snap, fills=None, fills_error=None):
    monkeypatch.setattr(worker, "fetch_account_snapshot", lambda _w: snap)

    def reader(_wallet, start_ms, end_ms):
        assert start_ms < end_ms
        if fills_error is not None:
            raise fills_error
        return list(fills or [])

    return worker.observe_one(factory, owner, wallet, fills_reader=reader)


# ---------------------------------------------------------------------------
# Source state
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_fresh_source_snapshot_is_verified(scenario):
    now = datetime.now(UTC)
    wallet, _ = add_monitored_wallet(scenario)
    set_wallet_evidence(scenario, wallet, now, success_age=3)
    produced = collect_critical_evidence(scenario, now=now)
    assert produced["source_state"]["status"] == "VERIFIED"
    assert produced["source_state"]["verified_wallets"] == 1


@pytest.mark.integration
def test_stale_source_snapshot_is_stale_and_blocks_healthy(scenario):
    now = datetime.now(UTC)
    wallet = seed_all_verified(scenario, now)
    set_wallet_evidence(scenario, wallet, now, success_age=600)
    evidence = global_health_evidence(scenario, feed_status="VERIFIED", now=now)
    assert evidence["critical_evidence"]["source_state"] == "STALE"
    assert evidence["state"] == "WATCH"


@pytest.mark.integration
def test_stale_upstream_source_time_is_not_fresh(scenario):
    """A fresh fetch of an old Hyperliquid state is stale data."""
    now = datetime.now(UTC)
    wallet, _ = add_monitored_wallet(scenario)
    set_wallet_evidence(scenario, wallet, now, success_age=2, source_skew=900)
    assert collect_critical_evidence(scenario, now=now)["source_state"][
        "status"] == "STALE"


@pytest.mark.integration
def test_worker_heartbeat_alone_never_verifies_source_state(scenario):
    add_monitored_wallet(scenario)  # healthy worker, but no observation
    evidence = global_health_evidence(scenario, feed_status="VERIFIED")
    assert evidence["position_worker_state"] == "ACTIVE"
    assert evidence["critical_evidence"]["source_state"] == "UNVERIFIED"
    assert evidence["state"] == "WATCH"


@pytest.mark.integration
def test_no_monitored_wallets_is_unverified_not_healthy(scenario):
    now = datetime.now(UTC)
    set_check(scenario, "clock", now, status="VERIFIED")
    set_check(scenario, "asset_risk", now, status="AVAILABLE")
    evidence = global_health_evidence(scenario, feed_status="VERIFIED", now=now)
    assert evidence["critical_evidence"]["source_state"] == "UNVERIFIED"
    assert evidence["critical_evidence_detail"]["source_state"]["reason"] == (
        "no_monitored_wallets"
    )
    assert evidence["state"] == "WATCH"


@pytest.mark.integration
def test_quiet_trader_with_healthy_source_feed_stays_verified(
    engine, factory, monitored, monkeypatch
):
    owner, wallet = monitored()
    positions = [("BTC", "LONG", "1", "100")]
    first_at = datetime.now(UTC) - timedelta(seconds=20)
    observe(factory, owner, wallet, monkeypatch,
            snapshot(wallet, positions, at=first_at))
    first = evidence_row(engine, wallet)
    observe(factory, owner, wallet, monkeypatch, snapshot(wallet, positions))
    second = evidence_row(engine, wallet)

    assert events(factory, wallet) == []  # inactivity: no position change
    assert second["last_success_at"] > first["last_success_at"]
    assert second["consecutive_failures"] == 0
    assert second["reconciliation_status"] == "VERIFIED"
    assert second["reconciliation_method"] == "CONTINUOUS_SNAPSHOT"
    with engine.connect() as connection:
        produced = collect_critical_evidence(connection)
    wallet_status = produced["source_state"]["wallets"][wallet[-6:]]
    assert wallet_status == "VERIFIED"


@pytest.mark.integration
def test_continuous_reconciliation_refreshes_monitor_timestamp(
    engine, factory, monitored, monkeypatch
):
    """Campaign defect D2: last_reconciliation_at follows every verified
    continuous reconciliation, not only the backfill path."""
    owner, wallet = monitored()
    positions = [("BTC", "LONG", "1", "100")]
    observe(factory, owner, wallet, monkeypatch,
            snapshot(wallet, positions, at=datetime.now(UTC) - timedelta(seconds=20)))
    observe(factory, owner, wallet, monkeypatch, snapshot(wallet, positions))
    with engine.connect() as connection:
        row = connection.execute(text("""
            SELECT m.last_reconciliation_at, e.reconciliation_checked_at
            FROM trader_position_monitor_states m
            JOIN trader_candidates c ON c.id = m.trader_candidate_id
            JOIN wallet_source_evidence e ON e.wallet_address = c.wallet_address
            WHERE c.wallet_address = :w
        """), {"w": wallet}).one()
    assert row.last_reconciliation_at is not None
    assert row.last_reconciliation_at == row.reconciliation_checked_at


@pytest.mark.integration
def test_fetch_failure_records_attempt_without_refreshing_freshness(
    engine, factory, monitored, monkeypatch
):
    owner, wallet = monitored()
    observe(factory, owner, wallet, monkeypatch,
            snapshot(wallet, [("BTC", "LONG", "1", "100")]))
    before = evidence_row(engine, wallet)

    def failing(_wallet):
        raise RuntimeError("Hyperliquid public info unavailable")

    monkeypatch.setattr(worker, "fetch_account_snapshot", failing)
    with pytest.raises(RuntimeError):
        worker.observe_one(factory, owner, wallet)
    after = evidence_row(engine, wallet)
    assert after["last_success_at"] == before["last_success_at"]
    assert after["consecutive_failures"] == 1
    assert after["last_observation_status"] == "FETCH_FAILED"
    assert after["last_failure_at"] > before["last_success_at"]


@pytest.mark.integration
def test_duplicate_source_events_never_refresh_or_duplicate(
    engine, factory, monitored, monkeypatch
):
    owner, wallet = monitored()
    observe(factory, owner, wallet, monkeypatch,
            snapshot(wallet, [("BTC", "LONG", "1", "100")],
                     at=datetime.now(UTC) - timedelta(seconds=10)))
    changed = snapshot(wallet, [("BTC", "LONG", "2", "100")])
    observe(factory, owner, wallet, monkeypatch, changed)
    first = evidence_row(engine, wallet)
    assert [e.event_type for e in events(factory, wallet)] == ["INCREASE"]

    # The identical response replayed (duplicate source event).
    result = observe(factory, owner, wallet, monkeypatch, changed)
    assert result["observation_status"] == "REJECTED_STALE"
    again = evidence_row(engine, wallet)
    assert again["last_success_at"] == first["last_success_at"]
    assert again["last_observation_status"] == "REJECTED_STALE"
    assert [e.event_type for e in events(factory, wallet)] == ["INCREASE"]


# ---------------------------------------------------------------------------
# Reconciliation
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_missing_reconciliation_is_unverified(scenario):
    now = datetime.now(UTC)
    wallet = seed_all_verified(scenario, now)
    set_wallet_evidence(scenario, wallet, now, reconciliation="UNVERIFIED")
    evidence = global_health_evidence(scenario, feed_status="VERIFIED", now=now)
    assert evidence["critical_evidence"]["reconciliation"] == "UNVERIFIED"
    assert evidence["state"] == "WATCH"
    assert evidence["new_risk_gate"] == "BLOCKED"


@pytest.mark.integration
def test_stale_reconciliation_blocks_healthy(scenario):
    now = datetime.now(UTC)
    wallet = seed_all_verified(scenario, now)
    set_wallet_evidence(scenario, wallet, now, reconciliation_age=3600)
    evidence = global_health_evidence(scenario, feed_status="VERIFIED", now=now)
    assert evidence["critical_evidence"]["reconciliation"] == "STALE"
    assert evidence["state"] == "WATCH"


@pytest.mark.integration
def test_unresolved_reconciliation_mismatch_requires_review(scenario):
    now = datetime.now(UTC)
    wallet = seed_all_verified(scenario, now)
    set_wallet_evidence(scenario, wallet, now, reconciliation="MISMATCH")
    evidence = global_health_evidence(scenario, feed_status="VERIFIED", now=now)
    assert evidence["critical_evidence"]["reconciliation"] == "MISMATCH"
    assert evidence["state"] == "REQUIRES_REVIEW"
    assert "reconciliation_mismatch" in evidence["reasons"]


@pytest.mark.integration
def test_recovery_after_restart_backfills_without_live_replay(
    engine, factory, monitored, monkeypatch
):
    owner, wallet = monitored()
    restart_gap = datetime.now(UTC) - timedelta(minutes=10)
    seed_checkpoint(factory, wallet, [("BTC", "LONG", "1", "100"),
                                      ("ETH", "SHORT", "2", "50")], restart_gap)
    fills = [
        fill("tid-1", "BTC", "B", "1", "110", restart_gap + timedelta(minutes=2)),
        fill("tid-2", "ETH", "B", "2", "45", restart_gap + timedelta(minutes=3)),
    ]
    current = snapshot(wallet, [("BTC", "LONG", "2", "105")])

    # Fresh engine: only durable state carries over the "restart".
    engine.dispose()
    result = observe(factory, owner, wallet, monkeypatch, current, fills=fills)

    assert result["observation_status"] == "RECONCILED_BACKFILL"
    row = evidence_row(engine, wallet)
    assert row["reconciliation_status"] == "VERIFIED"
    assert row["reconciliation_method"] == "FILL_BACKFILL"
    recovered = {e.asset: e for e in events(factory, wallet)}
    assert recovered["BTC"].event_type == "INCREASE"
    assert recovered["BTC"].raw_evidence["replay_policy"] == (
        "HISTORICAL_NOT_ACTIONABLE"
    )
    assert recovered["ETH"].event_type == "FULL_CLOSE"
    assert recovered["ETH"].raw_evidence["replay_policy"] == (
        "RISK_REDUCING_RECOVERED"
    )
    with factory() as session:
        baseline = session.execute(
            select(TraderPositionSnapshot.asset, TraderPositionSnapshot.size)
            .where(TraderPositionSnapshot.wallet_address == wallet)
        ).all()
    assert [(a, s) for a, s in baseline] == [("BTC", Decimal("2"))]

    # The new-risk gate never treats a replayed INCREASE as actionable,
    # while risk-reducing lifecycle handling is preserved.
    with engine.connect() as connection:
        increase_gate = copy_risk_gate(
            connection, wallet=wallet, event_type="INCREASE",
            raw_evidence=recovered["BTC"].raw_evidence,
        )
        close_gate = copy_risk_gate(
            connection, wallet=wallet, event_type="FULL_CLOSE",
            raw_evidence=recovered["ETH"].raw_evidence,
        )
    assert increase_gate["decision"] == "NEW_RISK_BLOCKED"
    assert "replay_policy:HISTORICAL_NOT_ACTIONABLE" in increase_gate["reasons"]
    assert close_gate["decision"] == "RISK_REDUCING_ALLOWED"
    assert increase_gate["execution"] == close_gate["execution"] == "DISABLED"


@pytest.mark.integration
def test_venue_rounded_entry_price_is_not_a_reconciliation_mismatch(
    engine, factory, monitored, monkeypatch
):
    owner, wallet = monitored()
    checkpoint = datetime.now(UTC) - timedelta(minutes=10)
    seed_checkpoint(factory, wallet, [("BTC", "LONG", "3", "100")], checkpoint)
    fills = [fill("r1", "BTC", "B", "1", "101", checkpoint + timedelta(minutes=1))]
    # Exact weighted entry is 100.25; the venue reports a rounded 100.3.
    current = snapshot(wallet, [("BTC", "LONG", "4", "100.3")])
    result = observe(factory, owner, wallet, monkeypatch, current, fills=fills)
    assert result["observation_status"] == "RECONCILED_BACKFILL"
    row = evidence_row(engine, wallet)
    assert row["reconciliation_status"] == "VERIFIED"
    assert row["reconciliation_detail"]["entry_price_matches"] is False
    # D4: the gap is reported (|100.25 - 100.3| / 100.3).
    assert row["reconciliation_detail"]["entry_price_max_relative_gap"] == (
        "0.00049850"
    )


@pytest.mark.integration
def test_size_difference_after_gap_is_a_mismatch(
    engine, factory, monitored, monkeypatch
):
    owner, wallet = monitored()
    checkpoint = datetime.now(UTC) - timedelta(minutes=10)
    seed_checkpoint(factory, wallet, [("BTC", "LONG", "3", "100")], checkpoint)
    fills = [fill("s1", "BTC", "B", "1", "101", checkpoint + timedelta(minutes=1))]
    current = snapshot(wallet, [("BTC", "LONG", "5", "100.3")])
    result = observe(factory, owner, wallet, monkeypatch, current, fills=fills)
    assert result["observation_status"] == "RECONCILIATION_MISMATCH"
    # The unreliable replayed INCREASE was rolled back, not recorded.
    assert events(factory, wallet) == []


@pytest.mark.integration
def test_backfill_unavailable_keeps_checkpoint_and_retries(
    engine, factory, monitored, monkeypatch
):
    owner, wallet = monitored()
    checkpoint = datetime.now(UTC) - timedelta(minutes=10)
    seed_checkpoint(factory, wallet, [("BTC", "LONG", "1", "100")], checkpoint)
    current = snapshot(wallet, [("BTC", "LONG", "3", "100"),
                                ("SOL", "LONG", "5", "20")])

    result = observe(factory, owner, wallet, monkeypatch, current,
                     fills_error=RuntimeError("fills endpoint down"))
    assert result["observation_status"] == "RECONCILIATION_UNAVAILABLE"
    row = evidence_row(engine, wallet)
    assert row["reconciliation_status"] == "UNAVAILABLE"
    assert row["last_success_at"] is not None  # source state itself is fresh
    assert events(factory, wallet) == []  # nothing replayed blindly
    with factory() as session:
        monitor = session.execute(
            select(TraderPositionMonitorState)
            .where(TraderPositionMonitorState.wallet_address == wallet)
        ).scalar_one()
    assert monitor.last_snapshot_at == checkpoint  # not advanced

    later = snapshot(wallet, [("BTC", "LONG", "3", "100"),
                              ("SOL", "LONG", "5", "20")])
    fills = [
        fill("a", "BTC", "B", "2", "100", checkpoint + timedelta(minutes=1)),
        fill("b", "SOL", "B", "5", "20", checkpoint + timedelta(minutes=2)),
    ]
    # Bounded backoff: the very next cycle does not retry the backfill.
    backing_off = observe(factory, owner, wallet, monkeypatch, later,
                          fills_error=AssertionError("must not be called"))
    assert backing_off["observation_status"] == "RECONCILIATION_UNAVAILABLE"
    assert backing_off["backfill_backing_off"] is True
    # Once the persisted backoff has elapsed, the retry converges.
    with engine.begin() as connection:
        connection.execute(text(
            "UPDATE wallet_source_evidence SET backfill_next_attempt_at = "
            "now() - interval '1 second' WHERE wallet_address = :w"
        ), {"w": wallet})
    retried = observe(factory, owner, wallet, monkeypatch, later, fills=fills)
    assert retried["observation_status"] == "RECONCILED_BACKFILL"
    assert evidence_row(engine, wallet)["reconciliation_status"] == "VERIFIED"


@pytest.mark.integration
def test_reconciliation_mismatch_is_state_convergent_and_reviewed(
    engine, factory, monitored, monkeypatch
):
    owner, wallet = monitored()
    checkpoint = datetime.now(UTC) - timedelta(minutes=10)
    seed_checkpoint(factory, wallet, [("BTC", "LONG", "2", "100"),
                                      ("ETH", "SHORT", "1", "50")], checkpoint)
    # Current state differs from the checkpoint but no fills explain it.
    current = snapshot(wallet, [("BTC", "LONG", "1", "100"),
                                ("SOL", "LONG", "3", "20")])
    result = observe(factory, owner, wallet, monkeypatch, current, fills=[])

    assert result["observation_status"] == "RECONCILIATION_MISMATCH"
    row = evidence_row(engine, wallet)
    assert row["reconciliation_status"] == "MISMATCH"
    assert row["mismatch_detected_at"] is not None
    detail = row["reconciliation_detail"]
    assert detail["suppressed_risk_increasing"] == [
        {"asset": "SOL", "event_type": "OPEN"}
    ]
    recorded = {(e.asset, e.event_type) for e in events(factory, wallet)}
    assert recorded == {("BTC", "REDUCE"), ("ETH", "FULL_CLOSE")}
    assert all(
        e.raw_evidence["replay_policy"] == "RISK_REDUCING_CONVERGENCE"
        for e in events(factory, wallet)
    )
    with factory() as session:
        baseline = dict(session.execute(
            select(TraderPositionSnapshot.asset, TraderPositionSnapshot.size)
            .where(TraderPositionSnapshot.wallet_address == wallet)
        ).all())
    assert baseline == {"BTC": Decimal("1"), "SOL": Decimal("3")}

    key = f"hyperliquid_info:{incident_type_for(wallet)}"
    with engine.connect() as connection:
        incident = connection.execute(text(
            "SELECT severity, lifecycle_status FROM service_incidents "
            "WHERE incident_key = :k AND lifecycle_status <> 'RESOLVED'"
        ), {"k": key}).mappings().one()
        health = global_health_evidence(connection)
    assert incident["severity"] == "CRITICAL"
    assert incident["lifecycle_status"] == "REQUIRES_REVIEW"
    assert "reconciliation_mismatch" in health["reasons"]
    assert health["state"] != "HEALTHY"

    # Review is refused until fresh verified source state follows the
    # mismatch; a later continuous observation does not clear it silently.
    with pytest.raises(ValueError):
        resolve_reconciliation_review(engine, wallet, actor_id="test",
                                      now=checkpoint)
    observe(factory, owner, wallet, monkeypatch,
            snapshot(wallet, [("BTC", "LONG", "1", "100"),
                              ("SOL", "LONG", "3", "20")]))
    assert evidence_row(engine, wallet)["reconciliation_status"] == "MISMATCH"

    reviewed = resolve_reconciliation_review(engine, wallet, actor_id="test")
    assert reviewed["incidents_resolved"] == 1
    row = evidence_row(engine, wallet)
    assert row["reconciliation_status"] == "VERIFIED"
    assert row["reconciliation_method"] == "OPERATOR_REVIEWED"
    with engine.connect() as connection:
        assert connection.execute(text(
            "SELECT count(*) FROM service_incidents WHERE incident_key = :k "
            "AND lifecycle_status <> 'RESOLVED'"), {"k": key}).scalar_one() == 0


# ---------------------------------------------------------------------------
# Clock
# ---------------------------------------------------------------------------


def test_clock_offset_measurement_uses_min_round_trip():
    ticks = iter([0.0, 0.5, 10.0, 10.05])
    wall = iter([1000.0, 2000.0])
    servers = iter([1000_000 + 900, 2000_000 + 1200])

    measurement = clock_health.measure_clock_offset(
        time_reader=lambda: next(servers),
        samples=2,
        max_rtt_ms=3000,
        wall_clock=lambda: next(wall),
        monotonic=lambda: next(ticks),
    )
    # Second sample: rtt 50 ms, local midpoint 2000025 ms, server 2001200.
    assert measurement["rtt_ms"] == 50.0
    assert measurement["offset_ms"] == 1175.0
    assert measurement["uncertainty_ms"] == 26.0


def test_clock_classification_thresholds():
    thresholds = EvidenceThresholds(clock_warning_ms=500, clock_critical_ms=2000)
    assert clock_health.classify_clock(
        {"offset_ms": 100, "uncertainty_ms": 20}, thresholds) == "VERIFIED"
    assert clock_health.classify_clock(
        {"offset_ms": 900, "uncertainty_ms": 20}, thresholds) == "WARNING"
    assert clock_health.classify_clock(
        {"offset_ms": -5000, "uncertainty_ms": 20}, thresholds) == "CRITICAL"
    # Too uncertain to prove it is within tolerance.
    assert clock_health.classify_clock(
        {"offset_ms": 100, "uncertainty_ms": 900}, thresholds) == "WARNING"


def test_evidence_thresholds_are_configurable_and_fail_safe():
    loaded = load_thresholds({
        "FOMOCOPY_CLOCK_WARNING_MS": "250",
        "FOMOCOPY_SOURCE_STATE_STALE_SECONDS": "90",
        "FOMOCOPY_CLOCK_CRITICAL_MS": "-4",
    })
    assert loaded.clock_warning_ms == 250
    assert loaded.source_state_stale_seconds == 90
    assert loaded.clock_critical_ms == 2000
    inverted = load_thresholds({"FOMOCOPY_CLOCK_WARNING_MS": "5000"})
    assert inverted.clock_warning_ms < inverted.clock_critical_ms


@pytest.mark.integration
def test_clock_skew_warning_and_critical(engine, clean_checks, lock_pid):
    # Committed producer runs first: an open scenario transaction would hold
    # row locks on the very incidents the producer opens and resolves.
    thresholds = EvidenceThresholds()
    warning = clock_health.run_clock_check(
        engine, thresholds=thresholds,
        measure=lambda **_: {"offset_ms": 1200.0, "uncertainty_ms": 20.0,
                             "source": "test"},
    )
    critical = clock_health.run_clock_check(
        engine, thresholds=thresholds,
        measure=lambda **_: {"offset_ms": -9000.0, "uncertainty_ms": 20.0,
                             "source": "test"},
    )
    assert warning["status"] == "WARNING"
    assert critical["status"] == "CRITICAL"

    connection = engine.connect()
    transaction = connection.begin()
    try:
        now = datetime.now(UTC)
        neutralize_shared_state(connection)  # hide the incidents committed above
        seed_verified_foundation(connection, lock_pid, now)
        seed_all_verified(connection, now)
        set_check(connection, "clock", now, status="WARNING")
        assert global_health_evidence(
            connection, feed_status="VERIFIED", now=now)["state"] == "WATCH"
        set_check(connection, "clock", now, status="CRITICAL")
        evidence = global_health_evidence(
            connection, feed_status="VERIFIED", now=now)
        assert evidence["state"] == "SAFE_MODE"
        assert "clock_offset_critical" in evidence["reasons"]
    finally:
        transaction.rollback()
        connection.close()


@pytest.mark.integration
def test_clock_source_unavailable_is_never_verified(engine, clean_checks):
    ok = clock_health.run_clock_check(
        engine, measure=lambda **_: {"offset_ms": 5.0, "uncertainty_ms": 20.0,
                                     "source": "test"})
    assert ok["status"] == "VERIFIED"

    def unavailable(**_):
        raise clock_health.ClockMeasurementUnavailable("source down")

    result = clock_health.run_clock_check(engine, measure=unavailable)
    assert result["status"] == "UNAVAILABLE"
    with engine.connect() as connection:
        row = connection.execute(text(
            "SELECT status, checked_at, last_success_at "
            "FROM critical_evidence_checks WHERE evidence_key = 'clock'"
        )).mappings().one()
        produced = collect_critical_evidence(connection)
        changes = connection.execute(text(
            "SELECT count(*) FROM audit_events "
            "WHERE action = 'clock_health_changed' AND occurred_at > now() - "
            "interval '1 minute'")).scalar_one()
    assert row["status"] == "UNAVAILABLE"
    assert row["last_success_at"] < row["checked_at"]  # prior success kept
    assert produced["clock"]["status"] == "UNAVAILABLE"
    assert changes >= 2


@pytest.mark.integration
def test_missing_or_stale_clock_measurement_is_not_verified(scenario):
    now = datetime.now(UTC)
    assert collect_critical_evidence(scenario, now=now)["clock"]["status"] == (
        "UNVERIFIED"
    )
    set_check(scenario, "clock", now, status="VERIFIED", age=3600)
    assert collect_critical_evidence(scenario, now=now)["clock"]["status"] == (
        "STALE"
    )


# ---------------------------------------------------------------------------
# Asset risk
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_asset_risk_service_unavailable(scenario):
    now = datetime.now(UTC)
    assert collect_critical_evidence(scenario, now=now)["asset_risk"][
        "status"] == "NOT_AVAILABLE"
    set_check(scenario, "asset_risk", now, status="UNAVAILABLE")
    produced = collect_critical_evidence(scenario, now=now)
    assert produced["asset_risk"]["status"] == "UNAVAILABLE"
    assert produced["asset_risk"]["service_status"] == "UNAVAILABLE"
    set_check(scenario, "asset_risk", now, status="AVAILABLE", age=3600)
    assert collect_critical_evidence(scenario, now=now)["asset_risk"][
        "status"] == "STALE"


@pytest.mark.integration
def test_asset_risk_producer_failure_records_unavailable(engine, clean_checks):
    class BrokenFactory:
        def __init__(self):
            self.calls = 0
            self.real = create_session_factory(engine)

        def begin(self):
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("registry unreachable")
            return self.real.begin()

    assert run_asset_risk_check(BrokenFactory())["status"] == "UNAVAILABLE"
    with engine.connect() as connection:
        assert connection.execute(text(
            "SELECT status FROM critical_evidence_checks "
            "WHERE evidence_key = 'asset_risk'")).scalar_one() == "UNAVAILABLE"


@pytest.mark.integration
def test_observed_assets_register_as_risk_unknown_and_stay_unknown(
    engine, factory, monitored, monkeypatch, clean_checks
):
    owner, wallet = monitored()
    asset = f"EVT{uuid4().hex[:6].upper()}"
    observe(factory, owner, wallet, monkeypatch,
            snapshot(wallet, [(asset, "LONG", "1", "10")]))
    from app.services import asset_risk_market_evidence as market_evidence

    original_select = market_evidence.select_assets_for_refresh

    def scoped(session, limit, only_asset_ids=None):
        rows = original_select(session, 1000, None)
        return [r for r in rows if r.market_identifier.endswith(f":{asset}")]

    monkeypatch.setattr(market_evidence, "select_assets_for_refresh", scoped)
    requests = []

    def fixture_fetch(body):
        requests.append(body["type"])
        if body["type"] == "metaAndAssetCtxs":
            return [{"universe": [{"name": asset, "szDecimals": 2}]},
                    [{"markPx": "10", "oraclePx": "10", "midPx": "10",
                      "dayNtlVlm": "50000000"}]]
        now_ms = int(datetime.now(UTC).timestamp() * 1000)
        return {"coin": asset, "time": now_ms, "levels": [
            [{"px": "9.999", "sz": "100000", "n": 1}],
            [{"px": "10.001", "sz": "100000", "n": 1}]]}

    assert run_asset_risk_check(factory, market_fetch=fixture_fetch)[
        "status"] == "AVAILABLE"
    assert run_asset_risk_check(factory, market_fetch=fixture_fetch)[
        "status"] == "AVAILABLE"
    assert set(requests) == {"metaAndAssetCtxs", "l2Book"}
    try:
        with factory() as session:
            row = session.execute(select(AssetRegistry).where(
                AssetRegistry.market_identifier == f"hyperliquid-perp:{asset}"
            )).scalar_one()
            assert row.risk_state == "RISK_UNKNOWN"
            assert row.authorization_state == "SHADOW_ONLY"
            assert row.risk_coverage["status"] == "RISK_COVERAGE_INCOMPLETE"
        with engine.connect() as connection:
            produced = collect_critical_evidence(connection)
        # Service available and fresh; the asset is still RISK_UNKNOWN even
        # with passing market evidence (no automatic RISK_NORMAL).
        assert produced["asset_risk"]["status"] == "VERIFIED"
        assert produced["asset_risk"]["risk_unknown_assets"] >= 1
        assert produced["asset_risk"]["critical_coverage_verified_assets"] >= 1
        assert produced["asset_risk"]["risk_approval"] == "NOT_GRANTED_BY_HEALTH"
        assert produced["asset_risk"]["asset_safety_implied"] is False
    finally:
        from tests.asset_risk_review_helpers import purge_asset_risk_rows

        with factory() as session:
            ids = session.execute(select(AssetRegistry.id).where(
                AssetRegistry.market_identifier == f"hyperliquid-perp:{asset}"
            )).scalars().all()
        purge_asset_risk_rows(engine, asset_ids=ids)


@pytest.mark.integration
def test_incomplete_risk_coverage_never_claims_full_coverage(scenario):
    now = datetime.now(UTC)
    wallet = seed_all_verified(scenario, now)
    candidate = scenario.execute(text(
        "SELECT id FROM trader_candidates WHERE wallet_address = :w"
    ), {"w": wallet}).scalar_one()
    a, b, c = (f"COV{uuid4().hex[:5].upper()}" for _ in range(3))
    for asset in (a, b, c):
        add_position(scenario, candidate, wallet, asset)
    add_registry_asset(scenario, a, risk_state="RISK_CAUTION", evaluated_age=60,
                       now=now)
    add_registry_asset(scenario, b, risk_state="RISK_UNKNOWN", now=now)
    # c is observed but not registered at all.
    evidence = global_health_evidence(scenario, feed_status="VERIFIED", now=now)
    detail = evidence["critical_evidence_detail"]["asset_risk"]
    # Master §56: Global Health needs the Asset Risk SERVICE, not per-asset
    # coverage. Held positions with an available producer do not by
    # themselves block HEALTHY; the per-asset gate blocks those assets.
    assert evidence["critical_evidence"]["asset_risk"] == "VERIFIED"
    assert evidence["state"] == "HEALTHY"
    assert (detail["observed_assets"], detail["critical_coverage_verified_assets"],
            detail["risk_unknown_assets"], detail["unregistered_assets"]) == (
        3, 0, 1, 1)
    assert detail["per_category"]["LIQUIDITY_RISK"]["MISSING"] == 2
    assert detail["risk_approval"] == "NOT_GRANTED_BY_HEALTH"
    gate = evidence["asset_risk_gate"]
    assert gate["new_open_blocked"] >= 2
    assert gate["new_open_allowed_evidence_only"] == 0
    assert gate["basis"] == "PER_ASSET_SEPARATE_FROM_GLOBAL_HEALTH"


@pytest.mark.integration
def test_critical_coverage_counts_only_critical_categories(scenario):
    from app.services.asset_risk_policy import (
        CRITICAL_COVERAGE_CATEGORIES,
        NON_CRITICAL_CATEGORIES,
    )

    now = datetime.now(UTC)
    wallet = seed_all_verified(scenario, now)
    candidate = scenario.execute(text(
        "SELECT id FROM trader_candidates WHERE wallet_address = :w"
    ), {"w": wallet}).scalar_one()
    covered, blocked = (f"CAT{uuid4().hex[:5].upper()}" for _ in range(2))
    for asset in (covered, blocked):
        add_position(scenario, candidate, wallet, asset)
    add_registry_asset(scenario, covered, risk_state="RISK_CAUTION",
                       evaluated_age=60, now=now)
    add_registry_asset(scenario, blocked, risk_state="RISK_BLOCKED",
                       evaluated_age=60, now=now)

    # One critical category missing: not critical coverage.
    set_category_coverage(scenario, covered, now,
                          categories=CRITICAL_COVERAGE_CATEGORIES[:-1])
    set_category_coverage(scenario, covered, now,
                          categories=NON_CRITICAL_CATEGORIES,
                          status="NOT_CONFIGURED")
    detail = collect_critical_evidence(scenario, now=now)["asset_risk"]
    assert detail["status"] == "VERIFIED"              # service availability
    assert detail["critical_coverage_verified_assets"] == 0
    assert detail["blocked_assets"] == 1

    # Every critical category verified; the nine others stay visible as
    # NOT_CONFIGURED and do not prevent critical coverage.
    set_category_coverage(scenario, covered, now,
                          categories=CRITICAL_COVERAGE_CATEGORIES)
    detail = collect_critical_evidence(scenario, now=now)["asset_risk"]
    assert detail["critical_coverage_verified_assets"] == 1
    assert detail["per_category"][NON_CRITICAL_CATEGORIES[0]]["NOT_CONFIGURED"] == 1

    # Expired critical evidence ages out at read time.
    set_category_coverage(scenario, covered, now,
                          categories=CRITICAL_COVERAGE_CATEGORIES[:1],
                          verified_age=7200, ttl=3600)
    detail = collect_critical_evidence(scenario, now=now)["asset_risk"]
    assert detail["critical_coverage_verified_assets"] == 0
    assert detail["per_category"][CRITICAL_COVERAGE_CATEGORIES[0]]["STALE"] == 1


@pytest.mark.integration
def test_verified_categories_never_cover_risk_unknown(scenario):
    from app.services.asset_risk_gate import evaluate_asset_risk_gate

    now = datetime.now(UTC)
    wallet = seed_all_verified(scenario, now)
    candidate = scenario.execute(text(
        "SELECT id FROM trader_candidates WHERE wallet_address = :w"
    ), {"w": wallet}).scalar_one()
    asset = f"UNK{uuid4().hex[:5].upper()}"
    add_position(scenario, candidate, wallet, asset)
    add_registry_asset(scenario, asset, risk_state="RISK_UNKNOWN", now=now)
    set_category_coverage(scenario, asset, now)
    detail = collect_critical_evidence(scenario, now=now)["asset_risk"]
    assert detail["risk_unknown_assets"] == 1
    decision = evaluate_asset_risk_gate(
        scenario, market_identifier=f"hyperliquid-perp:{asset}",
        action="NEW_OPEN_LIVE", now=now)
    assert decision["decision"] == "BLOCKED"
    assert "risk_state:RISK_UNKNOWN" in decision["reasons"]


@pytest.mark.integration
def test_normal_without_certified_critical_coverage_requires_review(scenario):
    now = datetime.now(UTC)
    wallet = seed_all_verified(scenario, now)
    candidate = scenario.execute(text(
        "SELECT id FROM trader_candidates WHERE wallet_address = :w"
    ), {"w": wallet}).scalar_one()
    asset = f"NRM{uuid4().hex[:5].upper()}"
    add_position(scenario, candidate, wallet, asset)
    add_registry_asset(scenario, asset, risk_state="RISK_NORMAL", now=now)
    evidence = global_health_evidence(scenario, feed_status="VERIFIED", now=now)
    assert evidence["state"] == "REQUIRES_REVIEW"
    assert "asset_risk_normal_without_coverage" in evidence["reasons"]


@pytest.mark.integration
def test_feed_specific_freshness(scenario):
    now = datetime.now(UTC)
    seed_all_verified(scenario, now)
    assert global_health_evidence(scenario, feed_status="VERIFIED", now=now)[
        "state"] == "HEALTHY"
    # Socket connected and producer publishing, but the channel went silent.
    set_feed(scenario, now, message_age=300)
    evidence = global_health_evidence(scenario, feed_status="VERIFIED", now=now)
    assert evidence["critical_evidence"]["market_feed"] == "STALE"
    assert evidence["state"] == "WATCH"
    # The producer itself stopped publishing.
    set_feed(scenario, now, message_age=2, published_age=600)
    assert collect_critical_evidence(scenario, now=now)["market_feeds"][
        "status"] == "STALE"
    # No per-feed evidence at all.
    scenario.execute(text("DELETE FROM market_feed_freshness"))
    evidence = global_health_evidence(scenario, feed_status="VERIFIED", now=now)
    assert evidence["critical_evidence"]["market_feed"] == "UNVERIFIED"


@pytest.mark.integration
def test_live_authorized_asset_without_verified_risk_requires_review(scenario):
    scenario.execute(text("""
        INSERT INTO asset_registry
            (id, asset_symbol, market_identifier, authorization_state,
             risk_state, risk_coverage, risk_categories)
        VALUES (:id, 'BTC', :market, 'LIVE_AUTHORIZED', 'RISK_UNKNOWN',
                CAST('{"status":"RISK_COVERAGE_INCOMPLETE"}' AS JSON),
                CAST('[]' AS JSON))
    """), {"id": uuid4(), "market": f"live-test-{uuid4().hex}"})
    evidence = global_health_evidence(scenario)
    assert evidence["state"] == "REQUIRES_REVIEW"
    assert evidence["assets_live_authorized_without_verified_risk"] == 1


# ---------------------------------------------------------------------------
# Global Health false-green prevention
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_all_verified_evidence_is_healthy(scenario):
    now = datetime.now(UTC)
    seed_all_verified(scenario, now)
    evidence = global_health_evidence(scenario, feed_status="VERIFIED", now=now)
    assert evidence["state"] == "HEALTHY"
    assert evidence["new_risk_gate"] == "OPEN_EVIDENCE_ONLY"
    assert evidence["execution"] == "DISABLED"


@pytest.mark.integration
@pytest.mark.parametrize("breaker", [
    "source_missing", "source_stale", "reconciliation_unavailable",
    "clock_missing", "clock_unavailable", "asset_producer_missing",
    "asset_producer_unavailable", "feed_unverified",
])
def test_false_healthy_prevention(scenario, breaker):
    now = datetime.now(UTC)
    wallet = seed_all_verified(scenario, now)
    feed = "VERIFIED"
    if breaker == "source_missing":
        scenario.execute(text("DELETE FROM wallet_source_evidence"))
    elif breaker == "source_stale":
        set_wallet_evidence(scenario, wallet, now, success_age=900)
    elif breaker == "reconciliation_unavailable":
        set_wallet_evidence(scenario, wallet, now, reconciliation="UNAVAILABLE")
    elif breaker == "clock_missing":
        scenario.execute(text(
            "DELETE FROM critical_evidence_checks WHERE evidence_key = 'clock'"))
    elif breaker == "clock_unavailable":
        set_check(scenario, "clock", now, status="UNAVAILABLE")
    elif breaker == "asset_producer_missing":
        scenario.execute(text(
            "DELETE FROM critical_evidence_checks "
            "WHERE evidence_key = 'asset_risk'"))
    elif breaker == "asset_producer_unavailable":
        set_check(scenario, "asset_risk", now, status="UNAVAILABLE")
    elif breaker == "feed_unverified":
        feed = "UNVERIFIED"
    evidence = global_health_evidence(scenario, feed_status=feed, now=now)
    assert evidence["state"] != "HEALTHY"
    assert evidence["new_risk_gate"] == "BLOCKED"
    assert evidence["unverified_critical_evidence"]


@pytest.mark.integration
def test_evidence_read_failure_fails_closed(scenario, monkeypatch):
    from app.services import critical_evidence

    def broken(*_args, **_kwargs):
        raise RuntimeError("simulated evidence read failure")

    now = datetime.now(UTC)
    seed_all_verified(scenario, now)
    monkeypatch.setattr(critical_evidence, "clock_evidence", broken)
    evidence = global_health_evidence(scenario, feed_status="VERIFIED", now=now)
    assert evidence["critical_evidence"]["clock"] == "UNVERIFIED"
    assert evidence["critical_evidence"]["source_state"] == "VERIFIED"
    assert evidence["state"] == "WATCH"


# ---------------------------------------------------------------------------
# Day-1 monitoring, consent and no-trading invariants
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_existing_day1_monitoring_still_refreshes_wallet_heartbeat(
    factory, monitored, monkeypatch
):
    owner, wallet = monitored()
    result = observe(factory, owner, wallet, monkeypatch,
                     snapshot(wallet, [("BTC", "LONG", "1", "100")]))
    assert result["initialized"] is True
    with factory() as session:
        heartbeat = session.execute(
            select(TraderWatchlist.last_heartbeat_at)
            .where(TraderWatchlist.wallet_address == wallet)
        ).scalar_one()
    assert heartbeat is not None
    assert worker.active_wallets(factory).count((owner, wallet)) == 1


@pytest.mark.integration
def test_revoked_consent_produces_no_source_evidence(
    engine, factory, monitored, monkeypatch
):
    owner, wallet = monitored()
    with factory.begin() as session:
        release_monitoring(session, owner_id=owner, wallet=wallet)
    result = observe(factory, owner, wallet, monkeypatch,
                     snapshot(wallet, [("BTC", "LONG", "1", "100")]))
    assert result["observation_status"] == "SKIPPED_NOT_AUTHORIZED"
    assert evidence_row(engine, wallet) is None
    with engine.connect() as connection:
        produced = collect_critical_evidence(connection)
    assert wallet[-6:] not in produced["source_state"]["wallets"]


@pytest.mark.integration
def test_revoked_wallet_is_not_counted_as_monitored(scenario):
    now = datetime.now(UTC)
    wallet, _ = add_monitored_wallet(scenario, revoked=True)
    set_wallet_evidence(scenario, wallet, now)
    produced = collect_critical_evidence(scenario, now=now)
    assert produced["source_state"]["monitored_wallets"] == 0
    assert produced["source_state"]["status"] == "UNVERIFIED"


def test_evidence_producers_never_execute_trades():
    root = pathlib.Path(__file__).resolve().parents[1]
    sources = [
        root / "app/services/critical_evidence.py",
        root / "app/services/clock_health.py",
        root / "app/services/asset_risk_health.py",
        root / "app/services/position_reconciliation.py",
    ]
    for source in sources:
        body = source.read_text()
        assert "/exchange" not in body
        assert '"order"' not in body
        assert "sign_l1_action" not in body
        assert "private_key" not in body.lower()


@pytest.mark.integration
def test_worker_evidence_producers_are_scheduled_and_isolated(engine, factory):
    """Producers run when due, never raise, and respect their interval."""
    calls = []
    original_clock = worker.run_clock_check
    original_asset = worker.run_asset_risk_check
    try:
        worker.run_clock_check = lambda *_a, **_k: calls.append("clock") or {}

        def failing(*_a, **_k):
            calls.append("asset")
            raise RuntimeError("boom")

        worker.run_asset_risk_check = failing
        schedule: dict = {}
        thresholds = EvidenceThresholds()
        worker.run_evidence_producers(engine, factory, thresholds=thresholds,
                                      schedule=schedule, now=100.0)
        worker.run_evidence_producers(engine, factory, thresholds=thresholds,
                                      schedule=schedule, now=101.0)
        worker.run_evidence_producers(engine, factory, thresholds=thresholds,
                                      schedule=schedule, now=1000.0)
    finally:
        worker.run_clock_check = original_clock
        worker.run_asset_risk_check = original_asset
    assert calls == ["clock", "asset", "clock", "asset"]
