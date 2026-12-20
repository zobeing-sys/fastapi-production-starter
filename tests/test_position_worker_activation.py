"""Worker-controlled SUBSCRIBING -> ACTIVE activation tests.

PostgreSQL tests use only the guarded, disposable TEST_DATABASE_URL.
Hyperliquid reads are mocked. These tests never submit orders, sign
transactions, or move funds.
"""

from __future__ import annotations

import threading
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import Mock
from uuid import uuid4

import pytest
from sqlalchemy import delete, func, select, text

from app.db.session import create_engine_from_settings, create_session_factory
from app.models.trader_candidate import TraderCandidate
from app.models.trader_position_snapshot import TraderPositionSnapshot
from app.models.trader_watchlist import TraderWatchlist
from app.services.hyperliquid_account_state import AccountSnapshot, PublicPosition
from app.services.trader_watchlist_service import release_monitoring
from app.workers import position_monitor_worker as worker

GRANTED_AT = datetime(2026, 1, 1, tzinfo=UTC)


@pytest.fixture(autouse=True)
def reset_lock_flag():
    worker.LOCK_LOST.clear()
    yield
    worker.LOCK_LOST.clear()


@pytest.fixture
def factory(migrated_postgres):
    engine = create_engine_from_settings(migrated_postgres)
    try:
        yield create_session_factory(engine)
    finally:
        engine.dispose()


@pytest.fixture
def held_worker_lock(factory):
    """Hold the real worker advisory lock on a dedicated connection."""
    engine = factory.kw["bind"]
    connection = engine.connect()
    pid = connection.execute(text("SELECT pg_backend_pid()")).scalar_one()
    acquired = connection.execute(
        text("SELECT pg_try_advisory_lock(:key)"),
        {"key": worker.LOCK_KEY},
    ).scalar_one()
    connection.commit()
    assert acquired is True
    try:
        yield pid
    finally:
        connection.execute(
            text("SELECT pg_advisory_unlock(:key)"),
            {"key": worker.LOCK_KEY},
        )
        connection.commit()
        connection.close()


@pytest.fixture
def rows(factory):
    """Create candidate + watchlist rows; clean them up afterwards."""
    wallets: list[str] = []

    def add(
        *,
        status: str = "SUBSCRIBING",
        slot: int | None = 1,
        consent: bool = True,
        revoked: bool = False,
        owner: str | None = None,
        wallet: str | None = None,
        heartbeat: datetime | None = None,
    ) -> tuple[str, str]:
        owner_id = owner or f"activation-{uuid4().hex}"
        address = wallet or ("0x" + uuid4().hex + uuid4().hex[:8])
        with factory.begin() as session:
            candidate = session.execute(
                select(TraderCandidate).where(
                    TraderCandidate.wallet_address == address
                )
            ).scalar_one_or_none()
            if candidate is None:
                candidate = TraderCandidate(
                    wallet_address=address,
                    source="activation_test",
                    display_label="Activation test",
                )
                session.add(candidate)
                session.flush()
                wallets.append(address)
            session.add(
                TraderWatchlist(
                    owner_id=owner_id,
                    trader_candidate_id=candidate.id,
                    wallet_address=address,
                    status=status,
                    slot_number=slot,
                    monitoring_authorized=consent and not revoked,
                    consent_granted_at=GRANTED_AT if consent else None,
                    consent_revoked_at=GRANTED_AT if revoked else None,
                    requested_at=GRANTED_AT,
                    last_heartbeat_at=heartbeat,
                )
            )
        return owner_id, address

    yield add

    if wallets:
        with factory.begin() as session:
            session.execute(
                delete(TraderCandidate).where(
                    TraderCandidate.wallet_address.in_(wallets)
                )
            )


def snapshot_for(wallet: str) -> AccountSnapshot:
    return AccountSnapshot(
        wallet=wallet,
        positions=(
            PublicPosition(
                asset="BTC",
                side="LONG",
                size=Decimal("1"),
                entry_price=Decimal("50000"),
            ),
        ),
        source_time_ms=None,
        observed_at=datetime.now(UTC),
    )


def entry(factory, owner: str, wallet: str) -> TraderWatchlist:
    with factory() as session:
        return session.execute(
            select(TraderWatchlist).where(
                TraderWatchlist.owner_id == owner,
                TraderWatchlist.wallet_address == wallet,
            )
        ).scalar_one()


def snapshot_count(factory, wallet: str) -> int:
    with factory() as session:
        return session.scalar(
            select(func.count())
            .select_from(TraderPositionSnapshot)
            .where(TraderPositionSnapshot.wallet_address == wallet)
        )


def assert_still_subscribing(factory, owner: str, wallet: str) -> None:
    stored = entry(factory, owner, wallet)
    assert stored.status == "SUBSCRIBING"
    assert stored.activated_at is None
    assert stored.last_heartbeat_at is None


# --- Successful activation --------------------------------------------------


@pytest.mark.integration
def test_successful_activation_then_observation(
    factory,
    rows,
    held_worker_lock,
    monkeypatch,
):
    owner, wallet = rows()
    fetch = Mock(side_effect=lambda w: snapshot_for(w))
    monkeypatch.setattr(worker, "fetch_account_snapshot", fetch)

    assert (owner, wallet) in worker.pending_activations(factory)
    assert (owner, wallet) not in worker.active_wallets(factory)

    result = worker.activate_one(
        factory,
        owner,
        wallet,
        lock_backend_pid=held_worker_lock,
    )

    assert result == {
        "activation_status": "ACTIVATED",
        "status": "ACTIVE",
        "trading": "disabled",
    }
    fetch.assert_called_once_with(wallet)
    stored = entry(factory, owner, wallet)
    assert stored.status == "ACTIVE"
    assert stored.activated_at is not None
    assert stored.last_heartbeat_at is not None
    assert stored.monitoring_authorized is True
    # Activation proves reachability only; it persists no snapshot.
    assert snapshot_count(factory, wallet) == 0

    assert (owner, wallet) in worker.active_wallets(factory)
    assert (owner, wallet) not in worker.pending_activations(factory)

    # The regular ACTIVE pipeline now observes and refreshes freshness.
    activation_heartbeat = stored.last_heartbeat_at
    time.sleep(0.01)
    observed = worker.observe_one(factory, owner, wallet)
    assert observed["initialized"] is True
    assert snapshot_count(factory, wallet) == 1
    assert entry(factory, owner, wallet).last_heartbeat_at > activation_heartbeat


# --- Missing / revoked consent ----------------------------------------------


@pytest.mark.integration
@pytest.mark.parametrize(
    ("consent", "revoked"),
    [(False, False), (True, True)],
    ids=["missing-consent", "revoked-consent"],
)
def test_subscribing_without_valid_consent_is_never_activated(
    factory,
    rows,
    held_worker_lock,
    monkeypatch,
    consent,
    revoked,
):
    owner, wallet = rows(consent=consent, revoked=revoked)
    fetch = Mock()
    monkeypatch.setattr(worker, "fetch_account_snapshot", fetch)

    assert (owner, wallet) not in worker.pending_activations(factory)
    result = worker.activate_one(
        factory,
        owner,
        wallet,
        lock_backend_pid=held_worker_lock,
    )

    assert result == {
        "activation_status": "SKIPPED_NOT_AUTHORIZED",
        "authorization_stage": "before_fetch",
    }
    fetch.assert_not_called()
    assert_still_subscribing(factory, owner, wallet)


@pytest.mark.integration
def test_subscribing_without_reserved_slot_is_never_activated(
    factory,
    rows,
    held_worker_lock,
    monkeypatch,
):
    owner, wallet = rows(slot=None)
    fetch = Mock()
    monkeypatch.setattr(worker, "fetch_account_snapshot", fetch)

    assert (owner, wallet) not in worker.pending_activations(factory)
    result = worker.activate_one(
        factory, owner, wallet, lock_backend_pid=held_worker_lock
    )

    assert result["activation_status"] == "SKIPPED_NOT_AUTHORIZED"
    fetch.assert_not_called()
    assert entry(factory, owner, wallet).status == "SUBSCRIBING"


@pytest.mark.integration
@pytest.mark.parametrize("status", ["REQUESTED", "DEGRADED", "RELEASING"])
def test_only_subscribing_entries_are_activated(
    factory,
    rows,
    held_worker_lock,
    monkeypatch,
    status,
):
    owner, wallet = rows(status=status, revoked=status == "RELEASING")
    fetch = Mock()
    monkeypatch.setattr(worker, "fetch_account_snapshot", fetch)

    result = worker.activate_one(
        factory, owner, wallet, lock_backend_pid=held_worker_lock
    )

    assert result["activation_status"] == "SKIPPED_NOT_AUTHORIZED"
    fetch.assert_not_called()
    assert entry(factory, owner, wallet).status == status


# --- Concurrent revocation --------------------------------------------------


@pytest.mark.integration
def test_revocation_during_fetch_prevents_activation(
    factory,
    rows,
    held_worker_lock,
    monkeypatch,
):
    owner, wallet = rows()

    def fetch_while_owner_revokes(w):
        with factory.begin() as session:
            release_monitoring(session, owner_id=owner, wallet=wallet)
        return snapshot_for(w)

    monkeypatch.setattr(worker, "fetch_account_snapshot", fetch_while_owner_revokes)

    result = worker.activate_one(
        factory, owner, wallet, lock_backend_pid=held_worker_lock
    )

    assert result == {
        "activation_status": "SKIPPED_NOT_AUTHORIZED",
        "authorization_stage": "before_activation",
    }
    stored = entry(factory, owner, wallet)
    assert stored.status == "RELEASING"
    assert stored.activated_at is None
    assert stored.monitoring_authorized is False
    assert (owner, wallet) not in worker.active_wallets(factory)


@pytest.mark.integration
def test_revocation_serializes_after_activation_and_wins(
    factory,
    rows,
    held_worker_lock,
    monkeypatch,
):
    """A revocation racing the activating transaction waits, then wins."""
    owner, wallet = rows()
    monkeypatch.setattr(worker, "fetch_account_snapshot", snapshot_for)

    activating = threading.Event()
    allow_commit = threading.Event()
    revocation_done = threading.Event()
    errors: list[BaseException] = []
    real_transition = worker.transition_monitoring

    def held_transition(*args, **kwargs):
        result = real_transition(*args, **kwargs)
        activating.set()
        if not allow_commit.wait(timeout=5):
            raise AssertionError("test did not release activation")
        return result

    monkeypatch.setattr(worker, "transition_monitoring", held_transition)

    def activate():
        try:
            worker.activate_one(
                factory, owner, wallet, lock_backend_pid=held_worker_lock
            )
        except BaseException as exc:
            errors.append(exc)

    def revoke():
        try:
            with factory.begin() as session:
                release_monitoring(session, owner_id=owner, wallet=wallet)
        except BaseException as exc:
            errors.append(exc)
        finally:
            revocation_done.set()

    activator = threading.Thread(target=activate, daemon=True)
    activator.start()
    assert activating.wait(timeout=5)

    revoker = threading.Thread(target=revoke, daemon=True)
    revoker.start()
    try:
        # Revocation needs the same owner advisory lock: it must wait.
        assert not revocation_done.wait(timeout=0.25)
    finally:
        allow_commit.set()

    activator.join(timeout=5)
    revoker.join(timeout=5)
    assert errors == []
    assert revocation_done.is_set()

    stored = entry(factory, owner, wallet)
    assert stored.status == "RELEASING"
    assert stored.monitoring_authorized is False
    # Revoked wallets are never observed afterwards.
    assert (owner, wallet) not in worker.active_wallets(factory)
    assert worker.observe_one(factory, owner, wallet)["observation_status"] == (
        "SKIPPED_NOT_AUTHORIZED"
    )


# --- Failed Hyperliquid observation -----------------------------------------


@pytest.mark.integration
@pytest.mark.parametrize(
    "fetch",
    [
        Mock(side_effect=RuntimeError("Hyperliquid public info unavailable")),
        Mock(side_effect=RuntimeError("Invalid Hyperliquid account state")),
        Mock(side_effect=TimeoutError("read timed out")),
    ],
    ids=["unavailable", "invalid-response", "timeout"],
)
def test_failed_fetch_never_activates(
    factory,
    rows,
    held_worker_lock,
    monkeypatch,
    fetch,
):
    owner, wallet = rows()
    monkeypatch.setattr(worker, "fetch_account_snapshot", fetch)

    with pytest.raises((RuntimeError, TimeoutError)):
        worker.activate_one(
            factory, owner, wallet, lock_backend_pid=held_worker_lock
        )

    assert_still_subscribing(factory, owner, wallet)
    assert (owner, wallet) in worker.pending_activations(factory)


@pytest.mark.integration
def test_snapshot_for_another_wallet_never_activates(
    factory,
    rows,
    held_worker_lock,
    monkeypatch,
):
    owner, wallet = rows()
    other = "0x" + "1" * 40
    monkeypatch.setattr(
        worker, "fetch_account_snapshot", lambda _w: snapshot_for(other)
    )

    with pytest.raises(RuntimeError, match="wallet mismatch"):
        worker.activate_one(
            factory, owner, wallet, lock_backend_pid=held_worker_lock
        )

    assert_still_subscribing(factory, owner, wallet)


@pytest.mark.integration
def test_malformed_snapshot_never_activates(
    factory,
    rows,
    held_worker_lock,
    monkeypatch,
):
    owner, wallet = rows()
    monkeypatch.setattr(worker, "fetch_account_snapshot", lambda _w: {"wallet": wallet})

    with pytest.raises(ValueError):
        worker.activate_one(
            factory, owner, wallet, lock_backend_pid=held_worker_lock
        )

    assert_still_subscribing(factory, owner, wallet)


# --- Worker lock loss -------------------------------------------------------


@pytest.mark.integration
def test_lock_lost_before_activation_raises(factory, rows, monkeypatch):
    owner, wallet = rows()
    fetch = Mock()
    monkeypatch.setattr(worker, "fetch_account_snapshot", fetch)
    worker.LOCK_LOST.set()

    with pytest.raises(RuntimeError, match="lock"):
        worker.activate_one(factory, owner, wallet, lock_backend_pid=0)

    fetch.assert_not_called()
    assert_still_subscribing(factory, owner, wallet)


@pytest.mark.integration
def test_lock_lost_during_fetch_never_activates(
    factory,
    rows,
    held_worker_lock,
    monkeypatch,
):
    owner, wallet = rows()

    def fetch_then_lose_lock(w):
        worker.LOCK_LOST.set()
        return snapshot_for(w)

    monkeypatch.setattr(worker, "fetch_account_snapshot", fetch_then_lose_lock)

    with pytest.raises(RuntimeError, match="lost authoritative lock"):
        worker.activate_one(
            factory, owner, wallet, lock_backend_pid=held_worker_lock
        )

    assert_still_subscribing(factory, owner, wallet)


@pytest.mark.integration
def test_advisory_lock_not_held_in_postgres_never_activates(
    factory,
    rows,
    monkeypatch,
):
    """LOCK_LOST may lag; pg_locks evidence is checked in the transaction."""
    owner, wallet = rows()
    monkeypatch.setattr(worker, "fetch_account_snapshot", snapshot_for)
    engine = factory.kw["bind"]
    with engine.connect() as unlocked:
        pid_without_lock = unlocked.execute(
            text("SELECT pg_backend_pid()")
        ).scalar_one()

        with pytest.raises(RuntimeError, match="advisory lock not held"):
            worker.activate_one(
                factory, owner, wallet, lock_backend_pid=pid_without_lock
            )

    assert_still_subscribing(factory, owner, wallet)


# --- Capacity and ownership invariants --------------------------------------


@pytest.mark.integration
def test_global_capacity_is_never_exceeded_by_activation(
    factory,
    rows,
    held_worker_lock,
    monkeypatch,
):
    monkeypatch.setattr(worker, "fetch_account_snapshot", snapshot_for)
    existing = len(worker.active_wallets(factory))
    for _ in range(worker.MAX_WALLETS - existing):
        rows(status="ACTIVE")
    owner, wallet = rows()

    result = worker.activate_one(
        factory, owner, wallet, lock_backend_pid=held_worker_lock
    )

    assert result["activation_status"] == "CAPACITY_EXHAUSTED"
    assert_still_subscribing(factory, owner, wallet)
    # The worker's own fail-closed capacity guard is not tripped.
    assert len(worker.active_wallets(factory)) == worker.MAX_WALLETS


@pytest.mark.integration
def test_wallet_active_for_another_owner_is_not_double_activated(
    factory,
    rows,
    held_worker_lock,
    monkeypatch,
):
    monkeypatch.setattr(worker, "fetch_account_snapshot", snapshot_for)
    _, wallet = rows(status="ACTIVE")
    owner, _ = rows(wallet=wallet)

    result = worker.activate_one(
        factory, owner, wallet, lock_backend_pid=held_worker_lock
    )

    assert result["activation_status"] == "WALLET_ACTIVE_FOR_OTHER_OWNER"
    assert_still_subscribing(factory, owner, wallet)
    worker.active_wallets(factory)  # must not raise


# --- Per-wallet heartbeat freshness -----------------------------------------


@pytest.mark.integration
def test_failed_observation_never_refreshes_heartbeat(
    factory,
    rows,
    monkeypatch,
):
    old = datetime.now(UTC) - timedelta(minutes=5)
    owner, wallet = rows(status="ACTIVE", heartbeat=old)
    monkeypatch.setattr(
        worker,
        "fetch_account_snapshot",
        Mock(side_effect=RuntimeError("Hyperliquid public info unavailable")),
    )

    with pytest.raises(RuntimeError):
        worker.observe_one(factory, owner, wallet)

    assert entry(factory, owner, wallet).last_heartbeat_at == old


@pytest.mark.integration
def test_stale_observation_never_refreshes_heartbeat(
    factory,
    rows,
    monkeypatch,
):
    old = datetime.now(UTC) - timedelta(minutes=5)
    owner, wallet = rows(status="ACTIVE", heartbeat=old)
    monkeypatch.setattr(worker, "fetch_account_snapshot", snapshot_for)
    monkeypatch.setattr(
        worker,
        "process_account_snapshot",
        lambda _s, _snap: {"observation_status": "REJECTED_STALE"},
    )

    worker.observe_one(factory, owner, wallet)

    assert entry(factory, owner, wallet).last_heartbeat_at == old


# --- End-to-end: the real worker loop activates a stuck wallet --------------


@pytest.mark.integration
def test_worker_loop_activates_stuck_subscribing_wallet(
    factory,
    rows,
    monkeypatch,
):
    """Reproduces production: SUBSCRIBING with consent + slot, worker running."""
    owner, wallet = rows()
    calls: list[str] = []

    def fetch(w):
        calls.append(w)
        return snapshot_for(w)

    monkeypatch.setattr(worker, "fetch_account_snapshot", fetch)
    monkeypatch.setattr(worker.signal, "signal", lambda *_args: None)
    monkeypatch.setattr(worker, "POLL_SECONDS", 0.2)
    monkeypatch.setattr(worker, "STOP", False)
    errors: list[BaseException] = []

    def run():
        try:
            worker.run()
        except BaseException as exc:
            errors.append(exc)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 10
        observed = False
        while time.monotonic() < deadline:
            stored = entry(factory, owner, wallet)
            if stored.status == "ACTIVE" and snapshot_count(factory, wallet):
                observed = True
                break
            time.sleep(0.1)
    finally:
        worker.request_stop(None, None)
        thread.join(timeout=10)

    assert not thread.is_alive()
    assert errors == []
    assert observed, "worker loop did not activate and observe the wallet"
    stored = entry(factory, owner, wallet)
    assert stored.status == "ACTIVE"
    heartbeat_age = datetime.now(UTC) - stored.last_heartbeat_at
    assert heartbeat_age < timedelta(seconds=30)
    assert set(calls) == {wallet}


# --- No trading execution ---------------------------------------------------


def test_activation_exposes_no_trading_operations():
    import inspect

    forbidden = {"order", "orders", "sign", "execute", "withdraw", "transfer",
                 "trade", "buy", "sell"}
    names = [
        name
        for name, value in inspect.getmembers(worker, inspect.isfunction)
        if value.__module__ == worker.__name__
    ]
    assert {"activate_one", "pending_activations"} <= set(names)
    assert not [n for n in names if forbidden & set(n.lower().split("_"))]

    source = inspect.getsource(worker)
    for needle in ("place_order", "/exchange", "private_key", "sign_l1_action"):
        assert needle not in source


@pytest.mark.integration
def test_activation_only_reads_public_state(
    factory,
    rows,
    held_worker_lock,
    monkeypatch,
):
    """Activation makes exactly one public read and writes only lifecycle."""
    owner, wallet = rows()
    fetch = Mock(side_effect=snapshot_for)
    monkeypatch.setattr(worker, "fetch_account_snapshot", fetch)

    result = worker.activate_one(
        factory, owner, wallet, lock_backend_pid=held_worker_lock
    )

    assert result["trading"] == "disabled"
    assert fetch.call_count == 1
    assert snapshot_count(factory, wallet) == 0


# --- Activation audit (campaign defect D3) ----------------------------------


@pytest.mark.integration
def test_activation_writes_its_own_audit_event(
    factory,
    rows,
    held_worker_lock,
    monkeypatch,
):
    """Activation is audited, not only the slot request."""
    owner, wallet = rows()
    monkeypatch.setattr(worker, "fetch_account_snapshot",
                        Mock(side_effect=lambda w: snapshot_for(w)))
    worker.activate_one(factory, owner, wallet,
                        lock_backend_pid=held_worker_lock)
    with factory() as session:
        found = session.execute(text("""
            SELECT actor_id, before_state, after_state FROM audit_events
            WHERE action = 'WATCHLIST_MONITORING_ACTIVATED' AND target = :w
        """), {"w": wallet}).all()
    assert len(found) == 1
    actor, before, after = found[0]
    assert actor == "position-monitor-primary"
    assert before["status"] == "SUBSCRIBING"
    assert after["status"] == "ACTIVE" and after["owner_id"] == owner
    assert after["monitoring_authorized"] is True
    assert after["trading"] == "disabled"


@pytest.mark.integration
def test_failed_activation_writes_no_activation_audit(
    factory,
    rows,
    held_worker_lock,
    monkeypatch,
):
    owner, wallet = rows()
    monkeypatch.setattr(worker, "fetch_account_snapshot",
                        Mock(side_effect=RuntimeError("fetch failed")))
    with pytest.raises(RuntimeError):
        worker.activate_one(factory, owner, wallet,
                            lock_backend_pid=held_worker_lock)
    with factory() as session:
        count = session.execute(text(
            "SELECT count(*) FROM audit_events "
            "WHERE action = 'WATCHLIST_MONITORING_ACTIVATED' AND target = :w"),
            {"w": wallet}).scalar_one()
    assert count == 0
