"""Safety coverage for the authenticated Base44 watchlist bridge.

All database integration tests use the guarded disposable TEST_DATABASE_URL.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import delete, select, text

from app.api.routes.watchlist import router
from app.core.config import get_settings
from app.db.session import create_engine_from_settings, create_session_factory
from app.models.trader_candidate import TraderCandidate
from app.models.trader_watchlist import TraderWatchlist
from app.services.trader_watchlist_service import (
    WatchlistLimitReached,
    confirm_release,
    get_owner_entries,
)


@pytest.fixture
def bridge(migrated_postgres):
    engine = create_engine_from_settings(migrated_postgres)
    factory = create_session_factory(engine)
    token = "watchlist-bridge-test-token-1234567890"
    application = FastAPI()
    application.state.engine = engine
    application.state.session_factory = factory
    application.state.settings = get_settings()
    application.state.settings.backend_service_token = token
    application.include_router(router)
    client = TestClient(application)
    try:
        yield client, factory, token
    finally:
        client.close()
        engine.dispose()


@pytest.fixture
def test_wallets(bridge):
    _, factory, _ = bridge
    wallets = ["0x" + uuid4().hex + uuid4().hex[:8] for _ in range(12)]
    with factory.begin() as session:
        session.add_all(
            TraderCandidate(
                wallet_address=wallet,
                source="watchlist_bridge_test",
                display_label="Watchlist bridge integration test",
            )
            for wallet in wallets
        )
    yield wallets
    with factory.begin() as session:
        session.execute(
            delete(TraderCandidate).where(TraderCandidate.wallet_address.in_(wallets))
        )


def auth(token):
    return {"Authorization": f"Bearer {token}"}


def payload(owner, authorized=True):
    return {"owner_id": owner, "explicitly_authorized": authorized}


@pytest.mark.integration
def test_request_requires_explicit_authorization_and_does_not_activate(bridge, test_wallets):
    client, factory, token = bridge
    owner, wallet = f"base44-{uuid4().hex}", test_wallets[0]
    denied = client.post(
        f"/service/watchlist/{wallet}/request",
        headers=auth(token),
        json=payload(owner, False),
    )
    assert denied.status_code == 403
    requested = client.post(
        f"/service/watchlist/{wallet}/request",
        headers=auth(token),
        json=payload(owner),
    )
    assert requested.status_code == 200
    assert requested.json()["entry"]["status"] == "REQUESTED"
    assert requested.json()["real_time_monitored"] is False
    with factory() as session:
        stored = session.execute(
            select(TraderWatchlist).where(TraderWatchlist.owner_id == owner)
        ).scalar_one()
        assert stored.status == "REQUESTED"
        assert stored.slot_number == 1
    assert client.get(
        f"/service/watchlist?owner_id={owner}", headers=auth(token)
    ).json()["data"][0]["real_time_monitored"] is False


@pytest.mark.integration
def test_activation_is_only_subscribing_until_worker_confirms(bridge, test_wallets):
    client, factory, token = bridge
    owner, wallet = f"base44-{uuid4().hex}", test_wallets[1]
    response = client.post(
        f"/service/watchlist/{wallet}/request",
        headers=auth(token),
        json=payload(owner),
    )
    assert response.status_code == 200
    activation = client.post(
        f"/service/watchlist/{wallet}/activate",
        headers=auth(token),
        json=payload(owner),
    )
    assert activation.status_code == 202
    assert activation.json()["entry"]["status"] == "SUBSCRIBING"
    assert activation.json()["real_time_monitored"] is False
    with factory() as session:
        entry = session.execute(
            select(TraderWatchlist).where(TraderWatchlist.owner_id == owner)
        ).scalar_one()
        assert entry.status == "SUBSCRIBING"
        assert entry.activated_at is None


@pytest.mark.integration
def test_limit_no_silent_eviction_and_release_keeps_history(bridge, test_wallets):
    client, factory, token = bridge
    owner = f"base44-{uuid4().hex}"
    for wallet in test_wallets[:10]:
        response = client.post(
            f"/service/watchlist/{wallet}/request",
            headers=auth(token),
            json=payload(owner),
        )
        assert response.status_code == 200
    before = client.get(
        f"/service/watchlist?owner_id={owner}", headers=auth(token)
    ).json()
    assert before["reserved_slots"] == 10
    eleventh = client.post(
        f"/service/watchlist/{test_wallets[10]}/request",
        headers=auth(token),
        json=payload(owner),
    )
    assert eleventh.status_code == 409
    after = client.get(
        f"/service/watchlist?owner_id={owner}", headers=auth(token)
    ).json()
    assert [entry["id"] for entry in after["data"]] == [
        entry["id"] for entry in before["data"]
    ]
    released_wallet = test_wallets[0]
    release = client.delete(
        f"/service/watchlist/{released_wallet}",
        params={"owner_id": owner, "explicitly_authorized": "true"},
        headers=auth(token),
    )
    assert release.status_code == 200
    assert release.json()["entry"]["status"] == "RELEASING"
    with factory.begin() as session:
        confirm_release(session, owner_id=owner, wallet=released_wallet)
    with factory() as session:
        entries = get_owner_entries(session, owner)
        assert len(entries) == 10
        released = next(entry for entry in entries if entry.wallet_address == released_wallet)
        assert released.status == "RELEASED"
        assert released.slot_number is None


@pytest.mark.integration
def test_status_and_authentication_are_explicit(bridge, test_wallets):
    client, _, token = bridge
    owner, wallet = f"base44-{uuid4().hex}", test_wallets[11]
    unauthenticated = client.get(f"/service/watchlist?owner_id={owner}")
    assert unauthenticated.status_code == 401
    requested = client.post(
        f"/service/watchlist/{wallet}/request",
        headers=auth(token),
        json=payload(owner),
    )
    assert requested.status_code == 200
    status_response = client.get(
        f"/service/watchlist/status?owner_id={owner}", headers=auth(token)
    )
    assert status_response.status_code == 200
    assert status_response.json()["reserved_slots"] == 1
    assert status_response.json()["active_wallets"] == 0
    assert status_response.json()["trading"] == "disabled"


@pytest.mark.integration
def test_concurrent_requests_for_last_slot_have_one_winner(bridge, test_wallets):
    client, factory, token = bridge
    owner = f"base44-{uuid4().hex}"
    for wallet in test_wallets[:9]:
        response = client.post(
            f"/service/watchlist/{wallet}/request",
            headers=auth(token),
            json=payload(owner),
        )
        assert response.status_code == 200

    def compete(wallet):
        with TestClient(client.app) as concurrent_client:
            return concurrent_client.post(
                f"/service/watchlist/{wallet}/request",
                headers=auth(token),
                json=payload(owner),
            ).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(compete, test_wallets[9:11]))
    assert sorted(results) == [200, 409]
    with factory() as session:
        entries = get_owner_entries(session, owner)
        assert len(entries) == 10
        assert sum(entry.slot_number is not None for entry in entries) == 10


@pytest.mark.integration
def test_followed_wallet_requires_separate_monitoring_request(bridge, test_wallets):
    client, factory, token = bridge
    owner = f"base44-{uuid4().hex}"
    with factory() as session:
        # Following/discovery alone creates no watchlist authorization.
        assert get_owner_entries(session, owner) == []
    status_response = client.get(
        f"/service/watchlist/status?owner_id={owner}", headers=auth(token)
    )
    assert status_response.json()["count"] == 0
    assert status_response.json()["real_time_monitored"] == 0
