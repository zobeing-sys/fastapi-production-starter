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
        with factory.begin() as session:
            wallet = create_test_trader(session)
            result = request_monitoring(
                session,
                owner_id=owner,
                wallet=wallet,
            )
            assert result["entry"]["status"] == "REQUESTED"

        with factory() as session:
            entries = get_owner_entries(session, owner)
            assert len(entries) == 1
            assert entries[0].status == "REQUESTED"
            assert entries[0].slot_number == 1
            assert entries[0].wallet_address == wallet

    finally:
        with factory.begin() as session:
            session.execute(
                text(
                    "DELETE FROM trader_watchlist "
                    "WHERE owner_id = :owner"
                ),
                {"owner": owner},
            )

            if wallet is not None:
                session.execute(
                    text(
                        "DELETE FROM trader_candidates "
                        "WHERE wallet_address = :wallet"
                    ),
                    {"wallet": wallet},
                )

        engine.dispose()

    assert result["changed"] is True
    assert result["entry"]["status"] == "REQUESTED"
    assert result["entry"]["slot_number"] == 1
    assert result["trading"] == "disabled"

    stored = session.execute(
        select(TraderWatchlist).where(
            TraderWatchlist.owner_id == watchlist_owner
        )
    ).scalar_one()

    assert stored.status == "REQUESTED"
    assert stored.slot_number == 1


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
def test_watchlist_survives_new_database_session(
    migrated_postgres,
):
    engine = create_engine_from_settings(
        migrated_postgres
    )
    factory = create_session_factory(engine)

    owner = f"durability-test-{uuid4().hex}"

    try:
        with factory.begin() as session:
            wallet = create_test_trader(session)

            result = request_monitoring(
                session,
                owner_id=owner,
                wallet=wallet,
            )

            assert result["entry"]["status"] == "REQUESTED"

        with factory() as session:
            entries = get_owner_entries(
                session,
                owner,
            )

            assert len(entries) == 1
            assert entries[0].status == "REQUESTED"
            assert entries[0].slot_number == 1
            assert entries[0].wallet_address == wallet

    finally:
        with factory.begin() as session:
            session.execute(
                text(
                    "DELETE FROM trader_watchlist "
                    "WHERE owner_id = :owner"
                ),
                {"owner": owner},
            )

            session.execute(
                text(
                    "DELETE FROM trader_candidates "
                    "WHERE wallet_address = :wallet"
                ),
                {"wallet": wallet},
            )

        engine.dispose()
