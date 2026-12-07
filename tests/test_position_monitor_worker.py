"""Safety tests for the Day-1 public position observer.

PostgreSQL tests use only the repository's guarded, disposable TEST_DATABASE_URL.
Hyperliquid reads are mocked; these tests never submit orders, sign, or move funds.
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from threading import Event, Thread
from uuid import uuid4

import pytest
from sqlalchemy import delete, func, select, text, update

from app.db.session import (
    create_engine_from_settings,
    create_session_factory,
)
from app.models.trader_candidate import TraderCandidate
from app.models.trader_position_event import TraderPositionEvent
from app.models.trader_position_monitor_state import (
    TraderPositionMonitorState,
)
from app.models.trader_position_snapshot import TraderPositionSnapshot
from app.models.trader_watchlist import TraderWatchlist
from app.services.hyperliquid_account_state import (
    AccountSnapshot,
    PublicPosition,
)
from app.services.position_snapshot_processor import (
    process_account_snapshot,
)
from app.workers import position_monitor_worker as worker


@pytest.fixture
def worker_factory(migrated_postgres):
    """Use only the disposable PostgreSQL guarded by tests/conftest.py."""
    engine = create_engine_from_settings(migrated_postgres)
    factory = create_session_factory(engine)
    try:
        yield factory
    finally:
        engine.dispose()


@pytest.fixture
def watchlist_rows(worker_factory):
    """Create uniquely named candidate/watchlist rows and clean them up."""
    created_wallets: list[str] = []

    def add(
        *,
        status: str | None = "ACTIVE",
        slot: int | None = 1,
        owner: str | None = None,
        wallet: str | None = None,
    ) -> tuple[str, str]:
        owner_id = owner or f"position-worker-{uuid4().hex}"
        wallet_address = wallet or (
            "0x" + uuid4().hex + uuid4().hex[:8]
        )
        with worker_factory.begin() as session:
            candidate = TraderCandidate(
                wallet_address=wallet_address,
                source="position_worker_test",
                display_label="Position worker test",
            )
            session.add(candidate)
            session.flush()
            if status is not None:
                session.add(
                    TraderWatchlist(
                        owner_id=owner_id,
                        trader_candidate_id=candidate.id,
                        wallet_address=wallet_address,
                        status=status,
                        slot_number=slot,
                    )
                )
        created_wallets.append(wallet_address)
        return owner_id, wallet_address

    yield add

    if created_wallets:
        with worker_factory.begin() as session:
            session.execute(
                delete(TraderCandidate).where(
                    TraderCandidate.wallet_address.in_(created_wallets)
                )
            )


def make_snapshot(wallet: str, *, size: str = "2") -> AccountSnapshot:
    return AccountSnapshot(
        wallet=wallet,
        positions=(
            PublicPosition(
                asset="BTC",
                side="LONG",
                size=Decimal(size),
                entry_price=Decimal("50000"),
            ),
        ),
        source_time_ms=None,
        observed_at=datetime.now(timezone.utc),
    )


@pytest.mark.integration
def test_empty_watchlist_monitors_no_wallets(
    worker_factory,
    watchlist_rows,
):
    # A discovered/followed candidate without a watchlist authorization
    # must not be interpreted as a monitored wallet.
    watchlist_rows(status=None)
    assert worker.active_wallets(worker_factory) == []


@pytest.mark.integration
def test_only_active_entries_with_reserved_slots_are_monitored(
    worker_factory,
    watchlist_rows,
):
    active = watchlist_rows(status="ACTIVE", slot=1)
    watchlist_rows(status="ACTIVE", slot=None)
    watchlist_rows(status="REQUESTED", slot=2)
    watchlist_rows(status=None)  # Followed/discovered, not authorized.

    assert worker.active_wallets(worker_factory) == [
        (active[0], active[1].lower())
    ]


@pytest.mark.integration
def test_follow_without_watchlist_entry_never_activates_monitoring(
    worker_factory,
    watchlist_rows,
):
    watchlist_rows(status=None)
    assert worker.active_wallets(worker_factory) == []


@pytest.mark.parametrize(
    "failure",
    [
        RuntimeError("Hyperliquid account state unavailable"),
        RuntimeError("Invalid Hyperliquid account state: malformed payload"),
    ],
    ids=["unavailable-info-endpoint", "invalid-upstream-response"],
)
def test_hyperliquid_failure_never_persists_snapshot_or_event(
    monkeypatch,
    failure,
):
    factory = object()
    persist = pytest.MonkeyPatch()
    processor = __import__(
        "unittest.mock", fromlist=["Mock"]
    ).Mock()
    monkeypatch.setattr(worker, "fetch_account_snapshot", lambda _wallet: (_ for _ in ()).throw(failure))
    monkeypatch.setattr(worker, "process_account_snapshot", processor)
    monkeypatch.setattr(
        worker,
        "still_active",
        lambda _factory, _owner, _wallet: True,
    )
    
    with pytest.raises(RuntimeError, match="Hyperliquid|Invalid"):
        worker.observe_one(factory, "owner", "0x" + "1" * 40)

    processor.assert_not_called()
    # The failure occurs before authorization or a persistence transaction.
    assert factory is not None
    persist.undo()


@pytest.mark.integration
def test_invalid_response_cannot_create_full_close_event(
    worker_factory,
    watchlist_rows,
    monkeypatch,
):
    owner, wallet = watchlist_rows()
    monkeypatch.setattr(
        worker,
        "fetch_account_snapshot",
        lambda _wallet: (_ for _ in ()).throw(
            RuntimeError("Invalid Hyperliquid account state")
        ),
    )

    with pytest.raises(RuntimeError, match="Invalid Hyperliquid"):
        worker.observe_one(worker_factory, owner, wallet)

    with worker_factory() as session:
        assert session.scalar(
            select(func.count()).select_from(TraderPositionSnapshot)
        ) == 0
        assert session.scalar(
            select(func.count()).select_from(TraderPositionEvent)
        ) == 0


@pytest.mark.integration
def test_snapshot_and_events_roll_back_in_the_same_transaction(
    worker_factory,
    watchlist_rows,
    monkeypatch,
):
    owner, wallet = watchlist_rows()
    with worker_factory.begin() as session:
        candidate = session.execute(
            select(TraderCandidate).where(
                TraderCandidate.wallet_address == wallet
            )
        ).scalar_one()
        session.add(
            TraderPositionSnapshot(
                trader_candidate_id=candidate.id,
                wallet_address=wallet,
                asset="BTC",
                side="LONG",
                size=Decimal("1"),
                entry_price=Decimal("50000"),
                source="hyperliquid",
                observed_at=datetime.now(timezone.utc),
            )
        )
        session.add(
            TraderPositionMonitorState(
                trader_candidate_id=candidate.id,
                wallet_address=wallet,
                baseline_initialized=True,
                last_observed_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
            )
        )

    monkeypatch.setattr(
        worker,
        "fetch_account_snapshot",
        lambda _wallet: make_snapshot(wallet),
    )

    def process_then_fail(session, snapshot):
        # The real processor flushes both the new baseline and its event;
        # raising afterward verifies the outer transaction rolls both back.
        process_account_snapshot(session, snapshot)
        raise RuntimeError("force transaction rollback")

    monkeypatch.setattr(worker, "process_account_snapshot", process_then_fail)
    with pytest.raises(RuntimeError, match="force transaction rollback"):
        worker.observe_one(worker_factory, owner, wallet)

    with worker_factory() as session:
        stored = session.execute(
            select(TraderPositionSnapshot).where(
                TraderPositionSnapshot.wallet_address == wallet
            )
        ).scalar_one()
        assert stored.size == Decimal("1")
        assert session.scalar(
            select(func.count())
            .select_from(TraderPositionEvent)
            .where(TraderPositionEvent.wallet_address == wallet)
        ) == 0


@pytest.mark.integration
def test_revoked_authorization_before_persistence_skips_processing(
    worker_factory,
    watchlist_rows,
    monkeypatch,
):
    owner, wallet = watchlist_rows()
    with worker_factory.begin() as session:
        session.execute(
            update(TraderWatchlist)
            .where(TraderWatchlist.wallet_address == wallet)
            .values(status="RELEASED", slot_number=None)
        )

    processor = __import__(
        "unittest.mock", fromlist=["Mock"]
    ).Mock()
    monkeypatch.setattr(
        worker,
        "fetch_account_snapshot",
        lambda _wallet: make_snapshot(wallet),
    )
    monkeypatch.setattr(worker, "process_account_snapshot", processor)

    result = worker.observe_one(worker_factory, owner, wallet)
    assert result["observation_status"] == "SKIPPED_NOT_AUTHORIZED"
    processor.assert_not_called()

    with worker_factory() as session:
        assert session.scalar(
            select(func.count())
            .select_from(TraderPositionSnapshot)
            .where(TraderPositionSnapshot.wallet_address == wallet)
        ) == 0
        assert session.scalar(
            select(func.count())
            .select_from(TraderPositionEvent)
            .where(TraderPositionEvent.wallet_address == wallet)
        ) == 0


@pytest.mark.integration
def test_authorization_row_lock_serializes_concurrent_revocation(
    worker_factory,
    watchlist_rows,
    monkeypatch,
):
    """A revocation cannot commit between authorization and persistence."""
    owner, wallet = watchlist_rows()
    processing = Event()
    allow_persistence_to_finish = Event()
    revocation_started = Event()
    revocation_finished = Event()
    errors: list[BaseException] = []

    def hold_persistence(_session, _snapshot):
        processing.set()
        if not allow_persistence_to_finish.wait(timeout=5):
            raise AssertionError("test did not release persistence")
        return {"observation_status": "PROCESSED"}

    monkeypatch.setattr(
        worker,
        "fetch_account_snapshot",
        lambda _wallet: make_snapshot(wallet),
    )
    monkeypatch.setattr(worker, "process_account_snapshot", hold_persistence)

    def observe():
        try:
            worker.observe_one(worker_factory, owner, wallet)
        except BaseException as exc:  # surfaced in the test thread
            errors.append(exc)

    def revoke():
        try:
            revocation_started.set()
            with worker_factory.begin() as session:
                session.execute(
                    update(TraderWatchlist)
                    .where(TraderWatchlist.wallet_address == wallet)
                    .values(status="RELEASED", slot_number=None)
                )
        except BaseException as exc:
            errors.append(exc)
        finally:
            revocation_finished.set()

    observer_thread = Thread(target=observe, daemon=True)
    observer_thread.start()
    assert processing.wait(timeout=5)

    revoker_thread = Thread(target=revoke, daemon=True)
    revoker_thread.start()
    assert revocation_started.wait(timeout=5)
    try:
        # The persistence transaction owns FOR UPDATE on the authorization row.
        assert not revocation_finished.wait(timeout=0.25)
    finally:
        allow_persistence_to_finish.set()

    observer_thread.join(timeout=5)
    revoker_thread.join(timeout=5)
    assert not observer_thread.is_alive()
    assert not revoker_thread.is_alive()
    assert errors == []
    assert revocation_finished.is_set()


@pytest.mark.integration
def test_global_capacity_over_ten_fails_closed(
    worker_factory,
    watchlist_rows,
):
    for _ in range(worker.MAX_WALLETS + 1):
        watchlist_rows(status="ACTIVE", slot=1)

    with pytest.raises(RuntimeError, match="capacity exceeded"):
        worker.active_wallets(worker_factory)


@pytest.mark.integration
def test_two_workers_cannot_acquire_authoritative_postgres_lock(
    worker_factory,
):
    engine = worker_factory.kw["bind"]
    first = engine.connect()
    second = engine.connect()
    try:
        first_result = first.execute(
            text("SELECT pg_try_advisory_lock(:key)"),
            {"key": worker.LOCK_KEY},
        ).scalar_one()
        first.commit()
        second_result = second.execute(
            text("SELECT pg_try_advisory_lock(:key)"),
            {"key": worker.LOCK_KEY},
        ).scalar_one()
        second.commit()

        assert first_result is True
        assert second_result is False
    finally:
        second.close()
        first.close()


@pytest.mark.parametrize("stop_signal", ["SIGTERM", "SIGINT"])
def test_shutdown_signal_closes_connection_and_disposes_engine(
    monkeypatch,
    stop_signal,
):
    class ScalarResult:
        def __init__(self, value):
            self.value = value

        def scalar_one(self):
            return self.value

    class FakeConnection:
        def __init__(self):
            self.calls = 0
            self.closed = False
            self.commits = 0

        def execute(self, _statement, _parameters=None):
            self.calls += 1
            return ScalarResult(123 if self.calls == 1 else True)

        def commit(self):
            self.commits += 1

        def close(self):
            self.closed = True

    class FakeEngine:
        def __init__(self):
            self.connection = FakeConnection()
            self.disposed = False

        def connect(self):
            return self.connection

        def dispose(self):
            self.disposed = True

    engine = FakeEngine()
    handlers = {}
    target = getattr(worker.signal, stop_signal)

    def register(signum, handler):
        handlers[signum] = handler
        if signum == target:
            handler(signum, None)

    monkeypatch.setattr(worker, "STOP", False)
    monkeypatch.setattr(worker.signal, "signal", register)
    monkeypatch.setattr(worker, "get_settings", lambda: object())
    monkeypatch.setattr(worker, "create_engine_from_settings", lambda _settings: engine)
    monkeypatch.setattr(worker, "create_session_factory", lambda _engine: object())

    worker.run()

    assert target in handlers
    assert worker.signal.SIGTERM in handlers
    assert worker.signal.SIGINT in handlers
    assert engine.connection.closed is True
    assert engine.disposed is True
