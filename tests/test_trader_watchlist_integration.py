"""
FomoCopy Day-1 - Watchlist PostgreSQL Integration Tests.

Uses isolated CI PostgreSQL database.

NO LIVE TRADING.
NO SIGNING.
NO ORDER EXECUTION.
NO FUNDS MOVEMENT.
"""

from uuid import uuid4

import pytest
from sqlalchemy import func, select, text

from app.db.session import (
    create_engine_from_settings,
    create_session_factory,
)
from app.models.trader_watchlist import TraderWatchlist
from app.services.trader_watchlist_service import (
    WatchlistInvalidTransition,
    WatchlistLimitReached,
    confirm_release,
    get_owner_entries,
    list_watchlist,
    record_monitoring_heartbeat,
    release_monitoring,
    request_monitoring,
    transition_monitoring,
)


@pytest.fixture
def watchlist_session(migrated_postgres):
    engine = create_engine_from_settings(
        migrated_postgres
    )
    factory = create_session_factory(engine)
    session = factory()

    try:
        yield session
    finally:
        session.rollback()
        session.close()
        engine.dispose()


@pytest.fixture
def watchlist_owner():
    return f"watchlist-test-{uuid4().hex}"


def create_test_trader(session):
    trader_id = uuid4()
    wallet = "0x" + uuid4().hex + uuid4().hex[:8]

    session.execute(
        text(
            """
            INSERT INTO trader_candidates (
                id,
                wallet_address,
                source,
                display_label
            )
            VALUES (
                :id,
                :wallet,
                'integration_test',
                'Watchlist Test Trader'
            )
            """
        ),
        {
            "id": trader_id,
            "wallet": wallet,
        },
    )

    session.flush()

    return wallet


def create_test_traders(session, count):
    return [
        create_test_trader(session)
        for _ in range(count)
    ]


@pytest.mark.integration
def test_watchlist_survives_new_database_session(
    migrated_postgres,
):
    engine = create_engine_from_settings(migrated_postgres)
    factory = create_session_factory(engine)
    owner = f"durability-test-{uuid4().hex}"
    wallet = None

    try:
        write_session = factory()
        try:
            wallet = create_test_trader(write_session)
            result = request_monitoring(
                write_session,
                owner_id=owner,
                wallet=wallet,
            )
            assert result["changed"] is True
            assert result["entry"]["status"] == "REQUESTED"
            assert result["entry"]["slot_number"] == 1
            assert result["trading"] == "disabled"

            write_session.commit()
        finally:
            write_session.close()

        # Query through a new session after the writing session committed
        # and closed, proving the record persisted in PostgreSQL.
        verification_session = factory()
        try:
            stored = verification_session.execute(
                select(TraderWatchlist).where(
                    TraderWatchlist.owner_id == owner
                )
            ).scalar_one()

            assert stored.status == "REQUESTED"
            assert stored.slot_number == 1
            assert stored.wallet_address == wallet
        finally:
            verification_session.close()

    finally:
        try:
            with factory.begin() as cleanup_session:
                cleanup_session.execute(
                    text(
                        "DELETE FROM trader_watchlist "
                        "WHERE owner_id = :owner"
                    ),
                    {"owner": owner},
                )

                if wallet is not None:
                    cleanup_session.execute(
                        text(
                            "DELETE FROM trader_candidates "
                            "WHERE wallet_address = :wallet"
                        ),
                        {"wallet": wallet},
                    )
        finally:
            engine.dispose()


@pytest.mark.integration
def test_ten_wallet_limit(
    watchlist_session,
    watchlist_owner,
):
    session = watchlist_session
    wallets = create_test_traders(session, 11)

    for wallet in wallets[:10]:
        result = request_monitoring(
            session,
            owner_id=watchlist_owner,
            wallet=wallet,
        )
        assert result["changed"] is True

    status = list_watchlist(
        session,
        watchlist_owner,
    )

    assert status["reserved_slots"] == 10
    assert status["remaining_slots"] == 0

    with pytest.raises(WatchlistLimitReached):
        request_monitoring(
            session,
            owner_id=watchlist_owner,
            wallet=wallets[10],
        )

    count = session.scalar(
        select(func.count())
        .select_from(TraderWatchlist)
        .where(
            TraderWatchlist.owner_id == watchlist_owner
        )
    )

    assert count == 10


@pytest.mark.integration
def test_duplicate_request_is_idempotent(
    watchlist_session,
    watchlist_owner,
):
    session = watchlist_session
    wallet = create_test_trader(session)

    first = request_monitoring(
        session,
        owner_id=watchlist_owner,
        wallet=wallet,
    )

    second = request_monitoring(
        session,
        owner_id=watchlist_owner,
        wallet=wallet,
    )

    assert first["changed"] is True
    assert second["changed"] is False

    assert (
        first["entry"]["id"]
        == second["entry"]["id"]
    )

    assert len(
        get_owner_entries(session, watchlist_owner)
    ) == 1


@pytest.mark.integration
def test_monitoring_lifecycle(
    watchlist_session,
    watchlist_owner,
):
    session = watchlist_session
    wallet = create_test_trader(session)

    request_monitoring(
        session,
        owner_id=watchlist_owner,
        wallet=wallet,
    )

    subscribing = transition_monitoring(
        session,
        owner_id=watchlist_owner,
        wallet=wallet,
        new_status="SUBSCRIBING",
    )

    assert subscribing["entry"]["status"] == "SUBSCRIBING"

    active = transition_monitoring(
        session,
        owner_id=watchlist_owner,
        wallet=wallet,
        new_status="ACTIVE",
    )

    assert active["entry"]["status"] == "ACTIVE"
    assert active["entry"]["activated_at"] is not None

    heartbeat = record_monitoring_heartbeat(
        session,
        owner_id=watchlist_owner,
        wallet=wallet,
    )

    assert heartbeat["updated"] is True

    releasing = release_monitoring(
        session,
        owner_id=watchlist_owner,
        wallet=wallet,
    )

    assert releasing["entry"]["status"] == "RELEASING"

    released = confirm_release(
        session,
        owner_id=watchlist_owner,
        wallet=wallet,
    )

    assert released["entry"]["status"] == "RELEASED"
    assert released["entry"]["slot_number"] is None


@pytest.mark.integration
def test_slot_reuse_after_release(
    watchlist_session,
    watchlist_owner,
):
    session = watchlist_session
    wallets = create_test_traders(session, 2)

    first = request_monitoring(
        session,
        owner_id=watchlist_owner,
        wallet=wallets[0],
    )

    assert first["entry"]["slot_number"] == 1

    release_monitoring(
        session,
        owner_id=watchlist_owner,
        wallet=wallets[0],
    )

    confirm_release(
        session,
        owner_id=watchlist_owner,
        wallet=wallets[0],
    )

    second = request_monitoring(
        session,
        owner_id=watchlist_owner,
        wallet=wallets[1],
    )

    assert second["entry"]["slot_number"] == 1


@pytest.mark.integration
def test_invalid_transition_rejected(
    watchlist_session,
    watchlist_owner,
):
    session = watchlist_session
    wallet = create_test_trader(session)

    request_monitoring(
        session,
        owner_id=watchlist_owner,
        wallet=wallet,
    )

    with pytest.raises(WatchlistInvalidTransition):
        transition_monitoring(
            session,
            owner_id=watchlist_owner,
            wallet=wallet,
            new_status="RELEASED",
        )


@pytest.mark.integration
def test_follow_does_not_activate_monitoring(
    watchlist_session,
    watchlist_owner,
):
    session = watchlist_session
    create_test_trader(session)

    result = list_watchlist(
        session,
        watchlist_owner,
    )

    assert result["count"] == 0
    assert result["reserved_slots"] == 0
    assert result["trading"] == "disabled"


@pytest.mark.integration
def test_monitoring_does_not_enable_trading(
    watchlist_session,
    watchlist_owner,
):
    session = watchlist_session
    wallet = create_test_trader(session)

    result = request_monitoring(
        session,
        owner_id=watchlist_owner,
        wallet=wallet,
    )

    assert result["entry"]["trading_enabled"] is False
    assert result["entry"]["copy_trading_enabled"] is False
    assert result["trading"] == "disabled"


@pytest.mark.integration
def test_concurrent_requests_respect_ten_slot_limit(
    migrated_postgres,
):
    """Two independent PostgreSQL transactions compete for one slot."""
    from concurrent.futures import ThreadPoolExecutor, wait
    from threading import Barrier

    engine = create_engine_from_settings(migrated_postgres)
    factory = create_session_factory(engine)
    owner = f"concurrency-test-{uuid4().hex}"
    wallets = []

    try:
        # Seed exactly eleven unique traders and reserve nine slots before
        # launching the competing requests.
        setup_session = factory()
        try:
            wallets = create_test_traders(setup_session, 11)
            assert len(set(wallets)) == 11

            for wallet in wallets[:9]:
                result = request_monitoring(
                    setup_session,
                    owner_id=owner,
                    wallet=wallet,
                )
                assert result["changed"] is True
            setup_session.commit()
        finally:
            setup_session.close()

        barrier = Barrier(2, timeout=5)

        def compete(wallet):
            session = factory()
            try:
                # Bound PostgreSQL lock and statement waits so a regression
                # cannot leave the integration test hanging indefinitely.
                session.execute(text("SET lock_timeout = '5s'"))
                session.execute(text("SET statement_timeout = '10s'"))
                barrier.wait(timeout=5)

                try:
                    result = request_monitoring(
                        session,
                        owner_id=owner,
                        wallet=wallet,
                    )
                    session.commit()
                    return ("succeeded", result)
                except WatchlistLimitReached:
                    session.rollback()
                    return ("limit_reached", None)
            finally:
                session.close()

        executor = ThreadPoolExecutor(max_workers=2)
        futures = [
            executor.submit(compete, wallets[9]),
            executor.submit(compete, wallets[10]),
        ]
        try:
            done, pending = wait(futures, timeout=15)
            assert not pending, "concurrent requests exceeded the 15s timeout"
            outcomes = [future.result(timeout=1) for future in done]
        finally:
            executor.shutdown(wait=True, cancel_futures=True)

        assert sorted(outcome[0] for outcome in outcomes) == [
            "limit_reached",
            "succeeded",
        ]

        verification_session = factory()
        try:
            status = list_watchlist(verification_session, owner)
            entries = get_owner_entries(verification_session, owner)

            assert status["reserved_slots"] == 10
            assert status["remaining_slots"] == 0
            assert len(entries) == 10

            allocated_slots = [entry.slot_number for entry in entries]
            assert len(set(allocated_slots)) == 10
            assert set(allocated_slots) == set(range(1, 11))

            allocated_wallets = {
                entry.wallet_address for entry in entries
            }
            assert set(wallets[:9]).issubset(allocated_wallets)
            assert len(allocated_wallets) == 10
            assert allocated_wallets.issubset(set(wallets))
        finally:
            verification_session.close()

    finally:
        try:
            with factory.begin() as cleanup_session:
                cleanup_session.execute(
                    text(
                        "DELETE FROM trader_watchlist "
                        "WHERE owner_id = :owner"
                    ),
                    {"owner": owner},
                )
                if wallets:
                    cleanup_session.execute(
                        text(
                            "DELETE FROM trader_candidates "
                            "WHERE wallet_address = ANY(:wallets)"
                        ),
                        {"wallets": wallets},
                    )

            # Confirm the test-owned rows were removed from the isolated DB.
            with factory() as verification_session:
                remaining_watchlist = verification_session.scalar(
                    select(func.count())
                    .select_from(TraderWatchlist)
                    .where(TraderWatchlist.owner_id == owner)
                )
                remaining_candidates = verification_session.scalar(
                    text(
                        "SELECT count(*) FROM trader_candidates "
                        "WHERE wallet_address = ANY(:wallets)"
                    ),
                    {"wallets": wallets},
                ) if wallets else 0
                assert remaining_watchlist == 0
                assert remaining_candidates == 0
        finally:
            engine.dispose()
