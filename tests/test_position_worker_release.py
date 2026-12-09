"""Worker-confirmed RELEASING -> RELEASED tests.

PostgreSQL tests use only the guarded, disposable TEST_DATABASE_URL.
Release never reads Hyperliquid: every test replaces the public fetch with a
mock and asserts it is never called during release. These tests never submit
orders, sign transactions, or move funds.
"""

from __future__ import annotations

import threading
import time
from datetime import UTC, datetime
from decimal import Decimal
from unittest.mock import Mock
from uuid import uuid4

import pytest
from sqlalchemy import delete, func, select, text

from app.db.session import create_engine_from_settings, create_session_factory
from app.models.trader_candidate import TraderCandidate
from app.models.trader_position_snapshot import TraderPositionSnapshot
from app.models.trader_watchlist import TraderWatchlist
from app.services import hyperliquid_account_state
from app.services.hyperliquid_account_state import AccountSnapshot, PublicPosition
from app.services.trader_watchlist_service import (
    WatchlistConsentRequired,
    WatchlistStateConflict,
    grant_monitoring_consent,
    release_monitoring,
    request_monitoring,
)
from app.workers import position_monitor_worker as worker

GRANTED_AT = datetime(2026, 1, 1, tzinfo=UTC)
REVOKED_AT = datetime(2026, 1, 2, tzinfo=UTC)


@pytest.fixture(autouse=True)
def reset_lock_flag():
    worker.LOCK_LOST.clear()
    yield
    worker.LOCK_LOST.clear()


@pytest.fixture
def no_fetch(monkeypatch):
    """Any Hyperliquid read during release is a test failure."""
    fetch = Mock(side_effect=AssertionError("Hyperliquid fetched in release"))
    monkeypatch.setattr(worker, "fetch_account_snapshot", fetch)
    monkeypatch.setattr(
        hyperliquid_account_state, "fetch_account_snapshot", fetch
    )
    return fetch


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
    """Create candidate + watchlist rows; clean them up afterwards.

    ``revoked=True`` stores a durable revocation; ``consent=False`` stores a
    legacy row that never had consent.
    """
    wallets: list[str] = []

    def add(
        *,
        status: str = "RELEASING",
        slot: int | None = 1,
        consent: bool = True,
        revoked: bool = True,
        owner: str | None = None,
        wallet: str | None = None,
    ) -> tuple[str, str]:
        owner_id = owner or f"release-{uuid4().hex}"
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
                    source="release_test",
                    display_label="Release test",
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
                    consent_revoked_at=REVOKED_AT if revoked else None,
                    requested_at=GRANTED_AT,
                    last_state_change_at=REVOKED_AT,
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


def consent_fields(stored: TraderWatchlist) -> tuple:
    return (
        stored.monitoring_authorized,
        stored.consent_granted_at,
        stored.consent_revoked_at,
    )


def assert_still_releasing(factory, owner: str, wallet: str, slot=1) -> None:
    stored = entry(factory, owner, wallet)
    assert stored.status == "RELEASING"
    assert stored.slot_number == slot
    assert stored.released_at is None
    assert stored.monitoring_authorized is False


# --- Successful release -----------------------------------------------------


@pytest.mark.integration
def test_revoked_releasing_wallet_is_released(
    factory, rows, held_worker_lock, no_fetch
):
    owner, wallet = rows()
    before = consent_fields(entry(factory, owner, wallet))
    assert (owner, wallet) in worker.pending_releases(factory)

    result = worker.release_one(
        factory, owner, wallet, lock_backend_pid=held_worker_lock
    )

    assert result == {
        "release_status": "RELEASED",
        "status": "RELEASED",
        "trading": "disabled",
    }
    stored = entry(factory, owner, wallet)
    assert stored.status == "RELEASED"
    assert stored.slot_number is None
    assert stored.released_at is not None
    # Revoked consent is preserved exactly; it is never restored.
    assert consent_fields(stored) == before
    assert stored.monitoring_authorized is False
    assert stored.consent_revoked_at == REVOKED_AT
    assert (owner, wallet) not in worker.pending_releases(factory)
    assert (owner, wallet) not in worker.pending_activations(factory)
    assert (owner, wallet) not in worker.active_wallets(factory)
    no_fetch.assert_not_called()


@pytest.mark.integration
def test_legacy_never_consented_releasing_wallet_is_released(
    factory, rows, held_worker_lock, no_fetch
):
    owner, wallet = rows(consent=False, revoked=False)

    result = worker.release_one(
        factory, owner, wallet, lock_backend_pid=held_worker_lock
    )

    assert result["release_status"] == "RELEASED"
    stored = entry(factory, owner, wallet)
    assert stored.status == "RELEASED"
    assert stored.slot_number is None
    assert stored.monitoring_authorized is False
    assert stored.consent_granted_at is None
    no_fetch.assert_not_called()


@pytest.mark.integration
def test_released_wallet_cannot_restart_without_new_explicit_consent(
    factory, rows, held_worker_lock, no_fetch
):
    owner, wallet = rows()
    worker.release_one(factory, owner, wallet, lock_backend_pid=held_worker_lock)

    with pytest.raises(WatchlistConsentRequired):
        with factory.begin() as session:
            request_monitoring(session, owner_id=owner, wallet=wallet)

    stored = entry(factory, owner, wallet)
    assert stored.status == "RELEASED"
    assert stored.slot_number is None
    assert stored.monitoring_authorized is False
    assert (owner, wallet) not in worker.pending_activations(factory)
    assert (owner, wallet) not in worker.active_wallets(factory)

    # Only a new explicit grant (the signed API path) can authorize again,
    # and the freed slot is reusable.
    with factory.begin() as session:
        grant_monitoring_consent(session, owner_id=owner, wallet=wallet)
        request_monitoring(session, owner_id=owner, wallet=wallet)
    stored = entry(factory, owner, wallet)
    assert stored.status == "REQUESTED"
    assert stored.slot_number == 1
    assert stored.consent_revoked_at is None
    assert stored.consent_granted_at > REVOKED_AT
    no_fetch.assert_not_called()


@pytest.mark.integration
def test_consent_cannot_be_regranted_before_release_is_confirmed(
    factory, rows, held_worker_lock, no_fetch
):
    owner, wallet = rows()
    with pytest.raises(WatchlistStateConflict):
        with factory.begin() as session:
            grant_monitoring_consent(session, owner_id=owner, wallet=wallet)
    assert_still_releasing(factory, owner, wallet)
    assert worker.release_one(
        factory, owner, wallet, lock_backend_pid=held_worker_lock
    )["release_status"] == "RELEASED"


# --- Never release without revoked consent / outside RELEASING -------------


@pytest.mark.integration
def test_releasing_with_active_consent_is_never_released(
    factory, rows, held_worker_lock, no_fetch
):
    owner, wallet = rows(consent=True, revoked=False)
    assert (owner, wallet) not in worker.pending_releases(factory)

    result = worker.release_one(
        factory, owner, wallet, lock_backend_pid=held_worker_lock
    )

    assert result["release_status"] == "SKIPPED_NOT_RELEASABLE"
    stored = entry(factory, owner, wallet)
    assert stored.status == "RELEASING"
    assert stored.slot_number == 1
    assert stored.monitoring_authorized is True
    no_fetch.assert_not_called()


@pytest.mark.integration
@pytest.mark.parametrize(
    "status", ["REQUESTED", "SUBSCRIBING", "ACTIVE", "DEGRADED"]
)
def test_only_releasing_entries_are_released(
    factory, rows, held_worker_lock, no_fetch, status
):
    owner, wallet = rows(status=status, revoked=True)
    assert (owner, wallet) not in worker.pending_releases(factory)

    result = worker.release_one(
        factory, owner, wallet, lock_backend_pid=held_worker_lock
    )

    assert result["release_status"] == "SKIPPED_NOT_RELEASABLE"
    stored = entry(factory, owner, wallet)
    assert stored.status == status
    assert stored.slot_number == 1
    assert stored.released_at is None
    no_fetch.assert_not_called()


@pytest.mark.integration
def test_releasing_without_slot_is_skipped(
    factory, rows, held_worker_lock, no_fetch
):
    owner, wallet = rows(slot=None)
    assert (owner, wallet) not in worker.pending_releases(factory)
    result = worker.release_one(
        factory, owner, wallet, lock_backend_pid=held_worker_lock
    )
    assert result["release_status"] == "SKIPPED_NOT_RELEASABLE"
    assert entry(factory, owner, wallet).status == "RELEASING"


@pytest.mark.integration
def test_unknown_entry_is_skipped(factory, held_worker_lock, no_fetch):
    result = worker.release_one(
        factory,
        f"release-{uuid4().hex}",
        "0x" + "0" * 40,
        lock_backend_pid=held_worker_lock,
    )
    assert result["release_status"] == "SKIPPED_NOT_RELEASABLE"


# --- Worker lock ------------------------------------------------------------


@pytest.mark.integration
def test_lock_lost_flag_prevents_release(factory, rows, no_fetch):
    owner, wallet = rows()
    worker.LOCK_LOST.set()
    with pytest.raises(RuntimeError, match="authoritative lock"):
        worker.release_one(factory, owner, wallet, lock_backend_pid=1)
    assert_still_releasing(factory, owner, wallet)


@pytest.mark.integration
def test_advisory_lock_not_held_in_postgres_prevents_release(
    factory, rows, no_fetch
):
    owner, wallet = rows()
    engine = factory.kw["bind"]
    with engine.connect() as connection:
        pid_without_lock = connection.execute(
            text("SELECT pg_backend_pid()")
        ).scalar_one()
        with pytest.raises(RuntimeError, match="not held at release"):
            worker.release_one(
                factory, owner, wallet, lock_backend_pid=pid_without_lock
            )
    assert_still_releasing(factory, owner, wallet)


@pytest.mark.integration
def test_lock_lost_during_release_rolls_back(
    factory, rows, held_worker_lock, monkeypatch, no_fetch
):
    """Lock evidence is checked after the row lock, before confirm_release."""
    owner, wallet = rows()

    def lose_lock(*_args, **_kwargs):
        worker.LOCK_LOST.set()
        return True

    monkeypatch.setattr(worker, "advisory_lock_is_held", lose_lock)
    with pytest.raises(RuntimeError, match="not held at release"):
        worker.release_one(
            factory, owner, wallet, lock_backend_pid=held_worker_lock
        )
    assert_still_releasing(factory, owner, wallet)


# --- Concurrency ------------------------------------------------------------


def _run(target, errors, done=None):
    def wrapped():
        try:
            target()
        except BaseException as exc:
            errors.append(exc)
        finally:
            if done is not None:
                done.set()

    thread = threading.Thread(target=wrapped, daemon=True)
    thread.start()
    return thread


@pytest.mark.integration
def test_release_waits_for_inflight_observation_persistence(
    factory, rows, held_worker_lock, monkeypatch
):
    """The owner advisory lock serializes release after in-flight persistence.

    Same owner: wallet A is mid-persistence in observe_one (holding the owner
    lock); releasing wallet B must wait until that transaction ends.
    """
    owner = f"release-{uuid4().hex}"
    _, active_wallet = rows(status="ACTIVE", revoked=False, owner=owner, slot=1)
    _, releasing_wallet = rows(owner=owner, slot=2)
    monkeypatch.setattr(worker, "fetch_account_snapshot", snapshot_for)

    persisting = threading.Event()
    allow_commit = threading.Event()
    release_done = threading.Event()
    errors: list[BaseException] = []
    results: list[dict] = []
    real_process = worker.process_account_snapshot

    def held_process(session, snapshot):
        result = real_process(session, snapshot)
        persisting.set()
        if not allow_commit.wait(timeout=5):
            raise AssertionError("test did not release observation")
        return result

    monkeypatch.setattr(worker, "process_account_snapshot", held_process)

    observer = _run(
        lambda: worker.observe_one(factory, owner, active_wallet), errors
    )
    assert persisting.wait(timeout=5)

    releaser = _run(
        lambda: results.append(
            worker.release_one(
                factory,
                owner,
                releasing_wallet,
                lock_backend_pid=held_worker_lock,
            )
        ),
        errors,
        release_done,
    )
    try:
        assert not release_done.wait(timeout=0.25)
        assert_still_releasing(factory, owner, releasing_wallet, slot=2)
    finally:
        allow_commit.set()

    observer.join(timeout=5)
    releaser.join(timeout=5)
    assert errors == []
    assert results == [
        {"release_status": "RELEASED", "status": "RELEASED", "trading": "disabled"}
    ]
    assert snapshot_count(factory, active_wallet) > 0
    assert entry(factory, owner, releasing_wallet).status == "RELEASED"
    assert entry(factory, owner, active_wallet).status == "ACTIVE"


@pytest.mark.integration
def test_release_waits_for_uncommitted_revocation_then_releases(
    factory, rows, held_worker_lock, no_fetch
):
    """An in-flight API revocation commits first; release then sees it."""
    owner, wallet = rows(status="ACTIVE", revoked=False)
    errors: list[BaseException] = []
    results: list[dict] = []
    release_done = threading.Event()

    session = factory()
    try:
        session.begin()
        release_monitoring(session, owner_id=owner, wallet=wallet)
        # Revocation flushed but not committed: owner lock is held.
        releaser = _run(
            lambda: results.append(
                worker.release_one(
                    factory, owner, wallet, lock_backend_pid=held_worker_lock
                )
            ),
            errors,
            release_done,
        )
        assert not release_done.wait(timeout=0.25)
        assert entry(factory, owner, wallet).status == "ACTIVE"
        session.commit()
    finally:
        session.close()

    releaser.join(timeout=5)
    assert errors == []
    assert results[0]["release_status"] == "RELEASED"
    stored = entry(factory, owner, wallet)
    assert stored.status == "RELEASED"
    assert stored.slot_number is None
    assert stored.monitoring_authorized is False
    assert stored.consent_revoked_at is not None


@pytest.mark.integration
def test_release_never_happens_if_inflight_revocation_rolls_back(
    factory, rows, held_worker_lock, no_fetch
):
    owner, wallet = rows(status="ACTIVE", revoked=False)
    errors: list[BaseException] = []
    results: list[dict] = []
    release_done = threading.Event()

    session = factory()
    try:
        session.begin()
        release_monitoring(session, owner_id=owner, wallet=wallet)
        releaser = _run(
            lambda: results.append(
                worker.release_one(
                    factory, owner, wallet, lock_backend_pid=held_worker_lock
                )
            ),
            errors,
            release_done,
        )
        assert not release_done.wait(timeout=0.25)
        session.rollback()
    finally:
        session.close()

    releaser.join(timeout=5)
    assert errors == []
    assert results[0]["release_status"] == "SKIPPED_NOT_RELEASABLE"
    stored = entry(factory, owner, wallet)
    assert stored.status == "ACTIVE"
    assert stored.slot_number == 1


@pytest.mark.integration
def test_release_waits_for_row_lock_and_rechecks_state(
    factory, rows, held_worker_lock, no_fetch
):
    """Defense in depth: a writer holding only the row lock blocks release,
    and release re-reads the row after the lock instead of overwriting it."""
    owner, wallet = rows()
    errors: list[BaseException] = []
    results: list[dict] = []
    release_done = threading.Event()
    sentinel = datetime(2026, 2, 1, tzinfo=UTC)

    session = factory()
    try:
        session.begin()
        locked = session.execute(
            select(TraderWatchlist)
            .where(TraderWatchlist.owner_id == owner)
            .where(TraderWatchlist.wallet_address == wallet)
            .with_for_update()
        ).scalar_one()
        releaser = _run(
            lambda: results.append(
                worker.release_one(
                    factory, owner, wallet, lock_backend_pid=held_worker_lock
                )
            ),
            errors,
            release_done,
        )
        assert not release_done.wait(timeout=0.25)
        assert_still_releasing(factory, owner, wallet)
        locked.status = "RELEASED"
        locked.slot_number = None
        locked.released_at = sentinel
        session.commit()
    finally:
        session.close()

    releaser.join(timeout=5)
    assert errors == []
    assert results == [
        {
            "release_status": "SKIPPED_NOT_RELEASABLE",
            "authorization_stage": "before_release",
        }
    ]
    stored = entry(factory, owner, wallet)
    assert stored.status == "RELEASED"
    assert stored.released_at == sentinel
    assert stored.monitoring_authorized is False


@pytest.mark.integration
def test_concurrent_releases_change_state_once(
    factory, rows, held_worker_lock, monkeypatch, no_fetch
):
    owner, wallet = rows()
    confirming = threading.Event()
    allow_commit = threading.Event()
    second_done = threading.Event()
    errors: list[BaseException] = []
    results: list[dict] = []
    real_confirm = worker.confirm_release
    calls: list[int] = []

    def held_confirm(*args, **kwargs):
        calls.append(1)
        result = real_confirm(*args, **kwargs)
        if len(calls) == 1:
            confirming.set()
            if not allow_commit.wait(timeout=5):
                raise AssertionError("test did not release first release")
        return result

    monkeypatch.setattr(worker, "confirm_release", held_confirm)

    def release():
        results.append(
            worker.release_one(
                factory, owner, wallet, lock_backend_pid=held_worker_lock
            )
        )

    first = _run(release, errors)
    assert confirming.wait(timeout=5)
    second = _run(release, errors, second_done)
    try:
        assert not second_done.wait(timeout=0.25)
    finally:
        allow_commit.set()
    first.join(timeout=5)
    second.join(timeout=5)

    assert errors == []
    assert sorted(r["release_status"] for r in results) == [
        "RELEASED",
        "SKIPPED_NOT_RELEASABLE",
    ]
    assert len(calls) == 1
    assert entry(factory, owner, wallet).status == "RELEASED"


@pytest.mark.integration
def test_regrant_racing_release_waits_and_never_restores_old_consent(
    factory, rows, held_worker_lock, monkeypatch, no_fetch
):
    """A grant racing confirm_release waits; it is a NEW consent, not a restore."""
    owner, wallet = rows()
    confirming = threading.Event()
    allow_commit = threading.Event()
    grant_done = threading.Event()
    errors: list[BaseException] = []
    real_confirm = worker.confirm_release

    def held_confirm(*args, **kwargs):
        result = real_confirm(*args, **kwargs)
        confirming.set()
        if not allow_commit.wait(timeout=5):
            raise AssertionError("test did not release release")
        return result

    monkeypatch.setattr(worker, "confirm_release", held_confirm)
    releaser = _run(
        lambda: worker.release_one(
            factory, owner, wallet, lock_backend_pid=held_worker_lock
        ),
        errors,
    )
    assert confirming.wait(timeout=5)

    def grant():
        with factory.begin() as session:
            grant_monitoring_consent(session, owner_id=owner, wallet=wallet)

    granter = _run(grant, errors, grant_done)
    try:
        assert not grant_done.wait(timeout=0.25)
    finally:
        allow_commit.set()
    releaser.join(timeout=5)
    granter.join(timeout=5)

    assert errors == []
    stored = entry(factory, owner, wallet)
    # Released first, then a separate explicit grant: no slot, not monitored.
    assert stored.status == "RELEASED"
    assert stored.slot_number is None
    assert stored.consent_granted_at > REVOKED_AT
    assert (owner, wallet) not in worker.active_wallets(factory)
    assert (owner, wallet) not in worker.pending_activations(factory)


# --- Full lifecycle ---------------------------------------------------------


@pytest.mark.integration
def test_active_revoke_release_stops_observation_before_slot_is_freed(
    factory, rows, held_worker_lock, monkeypatch
):
    owner, wallet = rows(status="ACTIVE", revoked=False)
    fetch = Mock(side_effect=snapshot_for)
    monkeypatch.setattr(worker, "fetch_account_snapshot", fetch)

    assert worker.observe_one(factory, owner, wallet).get(
        "observation_status"
    ) != "SKIPPED_NOT_AUTHORIZED"
    persisted = snapshot_count(factory, wallet)
    assert persisted > 0
    fetch.reset_mock()

    with factory.begin() as session:
        release_monitoring(session, owner_id=owner, wallet=wallet)

    # Monitoring stops immediately after revocation, slot still held.
    assert (owner, wallet) not in worker.active_wallets(factory)
    assert worker.observe_one(factory, owner, wallet)["observation_status"] == (
        "SKIPPED_NOT_AUTHORIZED"
    )
    assert_still_releasing(factory, owner, wallet)

    assert worker.release_one(
        factory, owner, wallet, lock_backend_pid=held_worker_lock
    )["release_status"] == "RELEASED"

    assert worker.observe_one(factory, owner, wallet)["observation_status"] == (
        "SKIPPED_NOT_AUTHORIZED"
    )
    fetch.assert_not_called()
    assert snapshot_count(factory, wallet) == persisted
    stored = entry(factory, owner, wallet)
    assert stored.status == "RELEASED"
    assert stored.slot_number is None
    assert stored.monitoring_authorized is False


@pytest.mark.integration
def test_worker_loop_releases_stuck_wallet_before_activations(
    factory, rows, monkeypatch
):
    """Reproduces production: revoked RELEASING row with worker running."""
    owner, releasing_wallet = rows()
    sub_owner, sub_wallet = rows(status="SUBSCRIBING", revoked=False)
    fetched: list[str] = []
    order: list[str] = []

    def fetch(w):
        fetched.append(w)
        return snapshot_for(w)

    real_release = worker.release_one
    real_activate = worker.activate_one

    def record_release(*args, **kwargs):
        order.append("release")
        return real_release(*args, **kwargs)

    def record_activate(*args, **kwargs):
        order.append("activate")
        return real_activate(*args, **kwargs)

    monkeypatch.setattr(worker, "fetch_account_snapshot", fetch)
    monkeypatch.setattr(worker, "release_one", record_release)
    monkeypatch.setattr(worker, "activate_one", record_activate)
    monkeypatch.setattr(worker.signal, "signal", lambda *_args: None)
    monkeypatch.setattr(worker, "POLL_SECONDS", 0.2)
    monkeypatch.setattr(worker, "STOP", False)
    errors: list[BaseException] = []

    thread = _run(worker.run, errors)
    try:
        deadline = time.monotonic() + 10
        done = False
        while time.monotonic() < deadline:
            released = entry(factory, owner, releasing_wallet)
            activated = entry(factory, sub_owner, sub_wallet)
            if released.status == "RELEASED" and activated.status == "ACTIVE":
                done = True
                break
            time.sleep(0.1)
    finally:
        worker.request_stop(None, None)
        thread.join(timeout=10)

    assert not thread.is_alive()
    assert errors == []
    assert done, "worker loop did not release the stuck RELEASING wallet"
    assert order[:2] == ["release", "activate"]
    stored = entry(factory, owner, releasing_wallet)
    assert stored.slot_number is None
    assert stored.monitoring_authorized is False
    assert stored.consent_revoked_at == REVOKED_AT
    # The revoked wallet is never read from Hyperliquid.
    assert releasing_wallet not in fetched
    assert snapshot_count(factory, releasing_wallet) == 0


# --- No trading execution ---------------------------------------------------


def test_release_exposes_no_trading_operations():
    import inspect

    forbidden = {"order", "orders", "sign", "execute", "withdraw", "transfer",
                 "trade", "buy", "sell"}
    names = [
        name
        for name, value in inspect.getmembers(worker, inspect.isfunction)
        if value.__module__ == worker.__name__
    ]
    assert {"release_one", "pending_releases"} <= set(names)
    assert not [n for n in names if forbidden & set(n.lower().split("_"))]

    release_source = inspect.getsource(worker.release_one)
    assert "fetch_account_snapshot(" not in release_source
    assert "consent_granted_at" not in release_source
    assert "monitoring_authorized" not in release_source
    source = inspect.getsource(worker)
    for needle in ("place_order", "/exchange", "private_key", "sign_l1_action"):
        assert needle not in source
