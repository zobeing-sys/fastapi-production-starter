"""
FomoCopy Day-1 - Global watchlist capacity PostgreSQL tests.

At most MAX_ACTIVE_WALLETS distinct source wallets may hold a monitoring
slot across ALL owners. A wallet holds a slot for one owner at a time.
Capacity is freed only when the worker confirms RELEASED.

Isolated test database only. NO TRADING. NO SIGNING. NO ORDERS.
"""

from concurrent.futures import ThreadPoolExecutor, wait
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import delete, select, text

from app.db.session import (
    create_engine_from_settings,
    create_session_factory,
)
from app.models.trader_candidate import TraderCandidate
from app.models.trader_watchlist import MAX_ACTIVE_WALLETS, TraderWatchlist
from app.services.trader_watchlist_service import (
    WatchlistGlobalCapacityReached,
    WatchlistLimitReached,
    WatchlistWalletUnavailable,
    capacity_evidence,
    confirm_release,
    grant_monitoring_consent,
    list_watchlist,
    release_monitoring,
    request_monitoring,
    slot_holders,
)


@pytest.fixture
def factory(migrated_postgres):
    engine = create_engine_from_settings(migrated_postgres)
    yield create_session_factory(engine)
    engine.dispose()


@pytest.fixture
def seeded(factory):
    """Create unique trader candidates; remove them (and rows) afterwards."""
    wallets: list[str] = []

    def make(count: int) -> list[str]:
        created = ["0x" + uuid4().hex + uuid4().hex[:8] for _ in range(count)]
        with factory.begin() as session:
            for wallet in created:
                session.add(
                    TraderCandidate(
                        wallet_address=wallet,
                        source="global_capacity_test",
                        display_label="Global capacity test",
                    )
                )
        wallets.extend(created)
        return created

    yield make

    if wallets:
        with factory.begin() as session:
            session.execute(
                delete(TraderCandidate).where(
                    TraderCandidate.wallet_address.in_(wallets)
                )
            )


def owner() -> str:
    return f"global-capacity-{uuid4().hex}"


def reserve(session, owner_id: str, wallet: str) -> dict:
    grant_monitoring_consent(session, owner_id=owner_id, wallet=wallet)
    return request_monitoring(session, owner_id=owner_id, wallet=wallet)


def baseline_used(factory) -> int:
    with factory() as session:
        used = len(slot_holders(session))
    assert used < MAX_ACTIVE_WALLETS - 1, (
        "test database already holds slots; run on a clean TEST_DATABASE_URL"
    )
    return used


def fill_to(factory, seeded, target: int) -> list[tuple[str, str]]:
    """Reserve wallets for DISTINCT owners until `target` are held."""
    free = target - baseline_used(factory)
    pairs = [(owner(), wallet) for wallet in seeded(free)]
    with factory.begin() as session:
        for owner_id, wallet in pairs:
            reserve(session, owner_id, wallet)
    return pairs


def bounded(session) -> None:
    session.execute(text("SET lock_timeout = '5s'"))
    session.execute(text("SET statement_timeout = '10s'"))


@pytest.mark.integration
def test_capacity_is_global_across_owners(factory, seeded):
    fill_to(factory, seeded, MAX_ACTIVE_WALLETS)
    (extra,) = seeded(1)
    newcomer = owner()

    with factory() as session:
        with pytest.raises(WatchlistGlobalCapacityReached):
            reserve(session, newcomer, extra)
        session.rollback()

        status = list_watchlist(session, newcomer)
        assert status["reserved_slots"] == 0
        assert status["remaining_slots"] == 0
        assert status["global_remaining_wallets"] == 0

        evidence = capacity_evidence(session)
        assert evidence["reserved_wallets"] == MAX_ACTIVE_WALLETS
        assert evidence["integrity"] == "CONSISTENT"


@pytest.mark.integration
def test_concurrent_owners_cannot_exceed_global_capacity(factory, seeded):
    fill_to(factory, seeded, MAX_ACTIVE_WALLETS - 1)
    contenders = [(owner(), wallet) for wallet in seeded(4)]
    barrier = Barrier(len(contenders), timeout=5)

    def compete(pair):
        owner_id, wallet = pair
        session = factory()
        try:
            bounded(session)
            barrier.wait(timeout=5)
            try:
                reserve(session, owner_id, wallet)
                session.commit()
                return "succeeded"
            except WatchlistLimitReached:
                session.rollback()
                return "limit_reached"
        finally:
            session.close()

    with ThreadPoolExecutor(max_workers=len(contenders)) as executor:
        futures = [executor.submit(compete, pair) for pair in contenders]
        done, pending = wait(futures, timeout=20)
        assert not pending
        outcomes = sorted(future.result() for future in done)

    assert outcomes == ["limit_reached"] * 3 + ["succeeded"]

    with factory() as session:
        assert len(slot_holders(session)) == MAX_ACTIVE_WALLETS


@pytest.mark.integration
def test_concurrent_owners_for_same_wallet_have_one_holder(factory, seeded):
    baseline_used(factory)
    (wallet,) = seeded(1)
    owners = [owner() for _ in range(4)]
    barrier = Barrier(len(owners), timeout=5)

    def compete(owner_id):
        session = factory()
        try:
            bounded(session)
            barrier.wait(timeout=5)
            try:
                reserve(session, owner_id, wallet)
                session.commit()
                return "succeeded"
            except WatchlistWalletUnavailable:
                session.rollback()
                return "wallet_unavailable"
        finally:
            session.close()

    with ThreadPoolExecutor(max_workers=len(owners)) as executor:
        futures = [executor.submit(compete, o) for o in owners]
        done, pending = wait(futures, timeout=20)
        assert not pending
        outcomes = sorted(future.result() for future in done)

    assert outcomes == ["succeeded"] + ["wallet_unavailable"] * 3

    with factory() as session:
        assert len(slot_holders(session)[wallet]) == 1
        # Losing owners keep no consent row (the API rolls back atomically).
        rows = session.execute(
            select(TraderWatchlist.owner_id).where(
                TraderWatchlist.wallet_address == wallet
            )
        ).scalars().all()
        assert len(rows) == 1


@pytest.mark.integration
def test_release_lifecycle_frees_capacity_only_after_confirmation(
    factory, seeded
):
    pairs = fill_to(factory, seeded, MAX_ACTIVE_WALLETS)
    released_owner, released_wallet = pairs[0]
    (extra,) = seeded(1)
    newcomer = owner()

    # Owner revocation -> RELEASING: the slot (and capacity) is still held.
    with factory.begin() as session:
        result = release_monitoring(
            session, owner_id=released_owner, wallet=released_wallet
        )
        assert result["entry"]["status"] == "RELEASING"

    with factory() as session:
        with pytest.raises(WatchlistGlobalCapacityReached):
            reserve(session, newcomer, extra)
        session.rollback()

    # Same wallet for another owner is still unavailable while RELEASING.
    with factory() as session:
        with pytest.raises(WatchlistWalletUnavailable):
            reserve(session, owner(), released_wallet)
        session.rollback()

    # Worker confirms RELEASED -> capacity becomes available.
    with factory.begin() as session:
        confirm_release(
            session, owner_id=released_owner, wallet=released_wallet
        )

    with factory.begin() as session:
        result = reserve(session, newcomer, extra)
        assert result["entry"]["status"] == "REQUESTED"

    with factory() as session:
        holders = slot_holders(session)
        assert len(holders) == MAX_ACTIVE_WALLETS
        assert released_wallet not in holders
        # Released row keeps its history; nothing else was touched.
        row = session.execute(
            select(TraderWatchlist).where(
                TraderWatchlist.owner_id == released_owner
            )
        ).scalar_one()
        assert row.status == "RELEASED"
        assert row.slot_number is None
        assert row.consent_revoked_at is not None
