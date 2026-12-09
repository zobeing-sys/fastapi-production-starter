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
    WatchlistConsentRequired,
    WatchlistInvalidTransition,
    WatchlistLimitReached,
    WatchlistStateConflict,
    confirm_release,
    get_owner_entries,
    grant_monitoring_consent,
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


def authorize_and_request(session, *, owner_id, wallet):
    """Mirror the authenticated API: explicit consent, then slot request."""
    grant_monitoring_consent(
        session,
        owner_id=owner_id,
        wallet=wallet,
    )
    return request_monitoring(
        session,
        owner_id=owner_id,
        wallet=wallet,
    )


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
            result = authorize_and_request(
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
        result = authorize_and_request(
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

    # Consent and slot reservation are one atomic unit (as in the API):
    # when the slot cannot be reserved, no consent row survives either.
    savepoint = session.begin_nested()
    with pytest.raises(WatchlistLimitReached):
        authorize_and_request(
            session,
            owner_id=watchlist_owner,
            wallet=wallets[10],
        )
    savepoint.rollback()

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

    first = authorize_and_request(
        session,
        owner_id=watchlist_owner,
        wallet=wallet,
    )

    second = authorize_and_request(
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

    authorize_and_request(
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

    first = authorize_and_request(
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

    second = authorize_and_request(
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

    authorize_and_request(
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

    result = authorize_and_request(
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
                result = authorize_and_request(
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
                    result = authorize_and_request(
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


# --- Explicit monitoring consent (PostgreSQL) ------------------------------


def stored_entry(session, owner, wallet):
    return session.execute(
        select(TraderWatchlist).where(
            TraderWatchlist.owner_id == owner,
            TraderWatchlist.wallet_address == wallet,
        )
    ).scalar_one_or_none()


@pytest.mark.integration
def test_request_without_consent_creates_nothing(
    watchlist_session,
    watchlist_owner,
):
    session = watchlist_session
    wallet = create_test_trader(session)

    with pytest.raises(WatchlistConsentRequired):
        request_monitoring(
            session,
            owner_id=watchlist_owner,
            wallet=wallet,
        )

    assert stored_entry(session, watchlist_owner, wallet) is None
    assert list_watchlist(session, watchlist_owner)["reserved_slots"] == 0


@pytest.mark.integration
def test_explicit_consent_is_durable_and_does_not_reserve_slot(
    watchlist_session,
    watchlist_owner,
):
    session = watchlist_session
    wallet = create_test_trader(session)

    result = grant_monitoring_consent(
        session,
        owner_id=watchlist_owner,
        wallet=wallet,
    )

    assert result["changed"] is True
    assert result["entry"]["monitoring_authorized"] is True
    assert result["entry"]["consent_granted_at"] is not None
    assert result["entry"]["status"] == "AVAILABLE"
    assert result["entry"]["slot_number"] is None
    assert result["trading"] == "disabled"

    session.expire_all()
    entry = stored_entry(session, watchlist_owner, wallet)
    assert entry.monitoring_authorized is True
    assert entry.consent_granted_at is not None
    assert entry.consent_revoked_at is None
    assert list_watchlist(session, watchlist_owner)["reserved_slots"] == 0


@pytest.mark.integration
def test_consent_is_owner_scoped(
    watchlist_session,
    watchlist_owner,
):
    session = watchlist_session
    wallet = create_test_trader(session)
    other_owner = f"{watchlist_owner}-other"

    authorize_and_request(
        session,
        owner_id=watchlist_owner,
        wallet=wallet,
    )

    # Another owner's consent never covers this owner's entry, and the
    # other owner cannot request monitoring without their own consent.
    with pytest.raises(WatchlistConsentRequired):
        request_monitoring(
            session,
            owner_id=other_owner,
            wallet=wallet,
        )

    assert stored_entry(session, other_owner, wallet) is None
    assert stored_entry(session, watchlist_owner, wallet).monitoring_authorized


@pytest.mark.integration
def test_revocation_blocks_reactivation_until_new_explicit_consent(
    watchlist_session,
    watchlist_owner,
):
    session = watchlist_session
    wallet = create_test_trader(session)

    authorize_and_request(
        session,
        owner_id=watchlist_owner,
        wallet=wallet,
    )
    transition_monitoring(
        session,
        owner_id=watchlist_owner,
        wallet=wallet,
        new_status="SUBSCRIBING",
    )
    transition_monitoring(
        session,
        owner_id=watchlist_owner,
        wallet=wallet,
        new_status="ACTIVE",
    )

    revoked = release_monitoring(
        session,
        owner_id=watchlist_owner,
        wallet=wallet,
    )

    assert revoked["entry"]["status"] == "RELEASING"
    assert revoked["entry"]["monitoring_authorized"] is False
    assert revoked["entry"]["consent_revoked_at"] is not None

    # Nothing can move a revoked entry back toward monitoring.
    for target in ("ACTIVE", "DEGRADED", "SUBSCRIBING", "REQUESTED"):
        with pytest.raises(WatchlistConsentRequired):
            transition_monitoring(
                session,
                owner_id=watchlist_owner,
                wallet=wallet,
                new_status=target,
            )

    with pytest.raises(WatchlistConsentRequired):
        record_monitoring_heartbeat(
            session,
            owner_id=watchlist_owner,
            wallet=wallet,
        )

    with pytest.raises(WatchlistConsentRequired):
        request_monitoring(
            session,
            owner_id=watchlist_owner,
            wallet=wallet,
        )

    # Re-granting is refused while the revoked slot is still held.
    with pytest.raises(WatchlistStateConflict):
        grant_monitoring_consent(
            session,
            owner_id=watchlist_owner,
            wallet=wallet,
        )

    released = confirm_release(
        session,
        owner_id=watchlist_owner,
        wallet=wallet,
    )
    assert released["entry"]["status"] == "RELEASED"
    assert released["entry"]["slot_number"] is None
    assert released["entry"]["monitoring_authorized"] is False

    # Only a new explicit grant allows a fresh request.
    again = authorize_and_request(
        session,
        owner_id=watchlist_owner,
        wallet=wallet,
    )
    assert again["entry"]["status"] == "REQUESTED"
    assert again["entry"]["monitoring_authorized"] is True
    assert again["entry"]["consent_revoked_at"] is None


@pytest.mark.integration
def test_legacy_active_entry_without_consent_cannot_progress(
    watchlist_session,
    watchlist_owner,
):
    """Rows that predate migration 0016 are not granted consent."""
    session = watchlist_session
    wallet = create_test_trader(session)
    candidate_id = session.execute(
        text(
            "SELECT id FROM trader_candidates "
            "WHERE wallet_address = :wallet"
        ),
        {"wallet": wallet},
    ).scalar_one()

    session.execute(
        text(
            """
            INSERT INTO trader_watchlist (
                id, owner_id, trader_candidate_id, wallet_address,
                status, slot_number
            )
            VALUES (:id, :owner, :candidate, :wallet, 'ACTIVE', 1)
            """
        ),
        {
            "id": uuid4(),
            "owner": watchlist_owner,
            "candidate": candidate_id,
            "wallet": wallet,
        },
    )
    session.flush()

    entry = stored_entry(session, watchlist_owner, wallet)
    assert entry.monitoring_authorized is False
    assert entry.consent_granted_at is None

    listed = list_watchlist(session, watchlist_owner)["data"][0]
    assert listed["status"] == "ACTIVE"
    assert listed["monitoring_authorized"] is False

    with pytest.raises(WatchlistConsentRequired):
        record_monitoring_heartbeat(
            session,
            owner_id=watchlist_owner,
            wallet=wallet,
        )

    with pytest.raises(WatchlistConsentRequired):
        transition_monitoring(
            session,
            owner_id=watchlist_owner,
            wallet=wallet,
            new_status="DEGRADED",
        )

    # The owner can still stop it without consent.
    released = release_monitoring(
        session,
        owner_id=watchlist_owner,
        wallet=wallet,
    )
    assert released["entry"]["status"] == "RELEASING"


@pytest.mark.integration
def test_consent_check_constraint_rejects_authorized_without_grant(
    watchlist_session,
    watchlist_owner,
):
    from sqlalchemy.exc import IntegrityError

    session = watchlist_session
    wallet = create_test_trader(session)
    grant_monitoring_consent(
        session,
        owner_id=watchlist_owner,
        wallet=wallet,
    )

    savepoint = session.begin_nested()
    with pytest.raises(IntegrityError, match="ck_watchlist_monitoring_consent"):
        session.execute(
            text(
                "UPDATE trader_watchlist "
                "SET consent_revoked_at = now() "
                "WHERE owner_id = :owner"
            ),
            {"owner": watchlist_owner},
        )
    savepoint.rollback()


def _cleanup_owner(factory, owner, wallets):
    with factory.begin() as cleanup_session:
        cleanup_session.execute(
            text("DELETE FROM trader_watchlist WHERE owner_id = :owner"),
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


def _run_concurrently(factory, operations):
    """Run each operation in its own PostgreSQL transaction at once."""
    from concurrent.futures import ThreadPoolExecutor, wait
    from threading import Barrier

    barrier = Barrier(len(operations), timeout=5)

    def run(operation):
        session = factory()
        try:
            session.execute(text("SET lock_timeout = '5s'"))
            session.execute(text("SET statement_timeout = '10s'"))
            barrier.wait(timeout=5)
            try:
                result = operation(session)
                session.commit()
                return ("ok", result)
            except Exception as exc:
                session.rollback()
                return ("error", exc)
        finally:
            session.close()

    executor = ThreadPoolExecutor(max_workers=len(operations))
    futures = [executor.submit(run, operation) for operation in operations]
    try:
        done, pending = wait(futures, timeout=15)
        assert not pending, "concurrent operations exceeded the 15s timeout"
        return [future.result(timeout=1) for future in futures]
    finally:
        executor.shutdown(wait=True, cancel_futures=True)


@pytest.mark.integration
def test_concurrent_release_revokes_once_and_keeps_slot(
    migrated_postgres,
):
    engine = create_engine_from_settings(migrated_postgres)
    factory = create_session_factory(engine)
    owner = f"concurrent-release-{uuid4().hex}"
    wallets = []

    try:
        with factory.begin() as setup_session:
            wallets = [create_test_trader(setup_session)]
            authorize_and_request(
                setup_session,
                owner_id=owner,
                wallet=wallets[0],
            )

        def release(session):
            return release_monitoring(
                session,
                owner_id=owner,
                wallet=wallets[0],
            )

        outcomes = _run_concurrently(factory, [release, release])

        assert [kind for kind, _ in outcomes] == ["ok", "ok"]
        transitioned = [
            result
            for _, result in outcomes
            if result.get("previous_status") == "REQUESTED"
        ]
        assert len(transitioned) == 1

        with factory() as session:
            entry = stored_entry(session, owner, wallets[0])
            assert entry.status == "RELEASING"
            assert entry.slot_number == 1
            assert entry.monitoring_authorized is False
            assert entry.consent_revoked_at is not None
            assert transitioned[0]["entry"]["consent_revoked_at"] is not None
    finally:
        try:
            _cleanup_owner(factory, owner, wallets)
        finally:
            engine.dispose()


@pytest.mark.integration
def test_concurrent_revocation_and_heartbeat_never_leave_consent(
    migrated_postgres,
):
    engine = create_engine_from_settings(migrated_postgres)
    factory = create_session_factory(engine)
    owner = f"concurrent-revoke-{uuid4().hex}"
    wallets = []

    try:
        with factory.begin() as setup_session:
            wallets = [create_test_trader(setup_session)]
            authorize_and_request(
                setup_session,
                owner_id=owner,
                wallet=wallets[0],
            )
            for status in ("SUBSCRIBING", "ACTIVE"):
                transition_monitoring(
                    setup_session,
                    owner_id=owner,
                    wallet=wallets[0],
                    new_status=status,
                )

        def revoke(session):
            return release_monitoring(
                session,
                owner_id=owner,
                wallet=wallets[0],
            )

        def heartbeat(session):
            return record_monitoring_heartbeat(
                session,
                owner_id=owner,
                wallet=wallets[0],
            )

        revoke_outcome, heartbeat_outcome = _run_concurrently(
            factory,
            [revoke, heartbeat],
        )

        assert revoke_outcome[0] == "ok"
        # Serialized by the owner advisory lock: the heartbeat either ran
        # first or was rejected for missing consent. It never re-enables.
        if heartbeat_outcome[0] == "error":
            assert isinstance(heartbeat_outcome[1], WatchlistConsentRequired)

        with factory() as session:
            entry = stored_entry(session, owner, wallets[0])
            assert entry.status == "RELEASING"
            assert entry.monitoring_authorized is False
            assert entry.consent_revoked_at is not None
    finally:
        try:
            _cleanup_owner(factory, owner, wallets)
        finally:
            engine.dispose()
