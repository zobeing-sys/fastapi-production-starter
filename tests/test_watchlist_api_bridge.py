"""Integration tests for the authenticated Base44 Watchlist API.

All PostgreSQL tests use the guarded disposable TEST_DATABASE_URL.
FOLLOW != MONITORING != TRADING.
"""

from __future__ import annotations

import hashlib
import hmac
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlencode
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from app.api.routes.watchlist import router
from app.core.config import get_settings
from app.db.session import (
    create_engine_from_settings,
    create_session_factory,
)
from app.models.trader_candidate import TraderCandidate
from app.models.trader_watchlist import TraderWatchlist
from app.services.trader_watchlist_service import (
    confirm_release,
    get_owner_entries,
)

TEST_SIGNING_SECRET = (
    "fomocopy-watchlist-test-signing-secret-"
    "not-for-production-123456789"
)


@pytest.fixture
def bridge(migrated_postgres):
    engine = create_engine_from_settings(migrated_postgres)
    factory = create_session_factory(engine)

    token = "watchlist-bridge-test-token-1234567890"

    application = FastAPI()
    application.state.engine = engine
    application.state.session_factory = factory

    settings = get_settings().model_copy(
        update={
            "backend_service_token": token,
            "watchlist_signing_secret": TEST_SIGNING_SECRET,
        }
    )

    application.state.settings = settings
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

    wallets = [
        "0x" + uuid4().hex + uuid4().hex[:8]
        for _ in range(12)
    ]

    with factory.begin() as session:
        session.add_all(
            TraderCandidate(
                wallet_address=wallet,
                source="watchlist_bridge_test",
                display_label="Watchlist bridge integration test",
            )
            for wallet in wallets
        )

    try:
        yield wallets
    finally:
        with factory.begin() as session:
            session.execute(
                delete(TraderCandidate).where(
                    TraderCandidate.wallet_address.in_(wallets)
                )
            )


def payload(owner, authorized=True):
    return {
        "owner_id": owner,
        "explicitly_authorized": authorized,
    }


def signed_headers(
    token,
    owner,
    method,
    path,
    params=None,
):
    timestamp = str(int(time.time()))

    query = urlencode(params) if params else ""

    path_and_query = (
        f"{path}?{query}"
        if query
        else path
    )

    canonical = "\n".join(
        [
            "v1",
            method.upper(),
            path_and_query,
            owner,
            timestamp,
        ]
    )

    signature = hmac.new(
        TEST_SIGNING_SECRET.encode("utf-8"),
        canonical.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()

    return {
        "Authorization": f"Bearer {token}",
        "X-Owner-Id": owner,
        "X-Owner-Timestamp": timestamp,
        "X-Owner-Signature": signature,
    }


def api_request(
    client,
    token,
    owner,
    method,
    path,
    *,
    params=None,
    body=None,
):
    headers = signed_headers(
        token,
        owner,
        method,
        path,
        params,
    )

    return client.request(
        method,
        path,
        headers=headers,
        params=params,
        json=body,
    )


def request_wallet(
    client,
    token,
    owner,
    wallet,
    authorized=True,
):
    return api_request(
        client,
        token,
        owner,
        "POST",
        f"/service/watchlist/{wallet}/request",
        body=payload(owner, authorized),
    )


def activate_wallet(client, token, owner, wallet):
    return api_request(
        client,
        token,
        owner,
        "POST",
        f"/service/watchlist/{wallet}/activate",
        body=payload(owner),
    )


def get_watchlist(client, token, owner):
    return api_request(
        client,
        token,
        owner,
        "GET",
        "/service/watchlist",
        params={"owner_id": owner},
    )


def get_status(client, token, owner):
    return api_request(
        client,
        token,
        owner,
        "GET",
        "/service/watchlist/status",
        params={"owner_id": owner},
    )


def release_wallet(client, token, owner, wallet):
    return api_request(
        client,
        token,
        owner,
        "DELETE",
        f"/service/watchlist/{wallet}",
        params={
            "owner_id": owner,
            "explicitly_authorized": "true",
        },
    )


@pytest.mark.integration
def test_request_requires_explicit_authorization_and_does_not_activate(
    bridge,
    test_wallets,
):
    client, factory, token = bridge
    owner = f"base44-{uuid4().hex}"
    wallet = test_wallets[0]

    denied = request_wallet(
        client,
        token,
        owner,
        wallet,
        authorized=False,
    )

    assert denied.status_code == 403

    requested = request_wallet(
        client,
        token,
        owner,
        wallet,
    )

    assert requested.status_code == 200
    assert requested.json()["entry"]["status"] == "REQUESTED"
    assert requested.json()["real_time_monitored"] is False

    with factory() as session:
        stored = session.execute(
            select(TraderWatchlist).where(
                TraderWatchlist.owner_id == owner
            )
        ).scalar_one()

        assert stored.status == "REQUESTED"
        assert stored.slot_number == 1

    response = get_watchlist(client, token, owner)

    assert response.status_code == 200
    assert response.json()["data"][0]["real_time_monitored"] is False


@pytest.mark.integration
def test_activation_is_only_subscribing_until_worker_confirms(
    bridge,
    test_wallets,
):
    client, factory, token = bridge
    owner = f"base44-{uuid4().hex}"
    wallet = test_wallets[1]

    response = request_wallet(
        client,
        token,
        owner,
        wallet,
    )

    assert response.status_code == 200

    activation = activate_wallet(
        client,
        token,
        owner,
        wallet,
    )

    assert activation.status_code == 202
    assert activation.json()["entry"]["status"] == "SUBSCRIBING"
    assert activation.json()["real_time_monitored"] is False

    with factory() as session:
        entry = session.execute(
            select(TraderWatchlist).where(
                TraderWatchlist.owner_id == owner
            )
        ).scalar_one()

        assert entry.status == "SUBSCRIBING"
        assert entry.activated_at is None


@pytest.mark.integration
def test_limit_no_silent_eviction_and_release_keeps_history(
    bridge,
    test_wallets,
):
    client, factory, token = bridge
    owner = f"base44-{uuid4().hex}"

    for wallet in test_wallets[:10]:
        response = request_wallet(
            client,
            token,
            owner,
            wallet,
        )
        assert response.status_code == 200

    before_response = get_watchlist(client, token, owner)

    assert before_response.status_code == 200

    before = before_response.json()

    assert before["reserved_slots"] == 10

    eleventh = request_wallet(
        client,
        token,
        owner,
        test_wallets[10],
    )

    assert eleventh.status_code == 409

    after_response = get_watchlist(client, token, owner)

    assert after_response.status_code == 200

    after = after_response.json()

    assert [entry["id"] for entry in after["data"]] == [
        entry["id"] for entry in before["data"]
    ]

    released_wallet = test_wallets[0]

    release = release_wallet(
        client,
        token,
        owner,
        released_wallet,
    )

    assert release.status_code == 200
    assert release.json()["entry"]["status"] == "RELEASING"

    with factory.begin() as session:
        confirm_release(
            session,
            owner_id=owner,
            wallet=released_wallet,
        )

    with factory() as session:
        entries = get_owner_entries(session, owner)

        assert len(entries) == 10

        released = next(
            entry
            for entry in entries
            if entry.wallet_address == released_wallet
        )

        assert released.status == "RELEASED"
        assert released.slot_number is None


@pytest.mark.integration
def test_status_and_authentication_are_explicit(
    bridge,
    test_wallets,
):
    client, _, token = bridge
    owner = f"base44-{uuid4().hex}"
    wallet = test_wallets[11]

    unauthenticated = client.get(
        "/service/watchlist",
        params={"owner_id": owner},
    )

    assert unauthenticated.status_code == 401

    requested = request_wallet(
        client,
        token,
        owner,
        wallet,
    )

    assert requested.status_code == 200

    status_response = get_status(
        client,
        token,
        owner,
    )

    assert status_response.status_code == 200
    assert status_response.json()["reserved_slots"] == 1
    assert status_response.json()["active_wallets"] == 0
    assert status_response.json()["trading"] == "disabled"


@pytest.mark.integration
def test_concurrent_requests_for_last_slot_have_one_winner(
    bridge,
    test_wallets,
):
    client, factory, token = bridge
    owner = f"base44-{uuid4().hex}"

    for wallet in test_wallets[:9]:
        response = request_wallet(
            client,
            token,
            owner,
            wallet,
        )
        assert response.status_code == 200

    def compete(wallet):
        with TestClient(client.app) as concurrent_client:
            response = request_wallet(
                concurrent_client,
                token,
                owner,
                wallet,
            )
            return response.status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(
                compete,
                test_wallets[9:11],
            )
        )

    assert sorted(results) == [200, 409]

    with factory() as session:
        entries = get_owner_entries(session, owner)

        assert len(entries) == 10
        assert sum(
            entry.slot_number is not None
            for entry in entries
        ) == 10


@pytest.mark.integration
def test_followed_wallet_requires_separate_monitoring_request(
    bridge,
    test_wallets,
):
    client, factory, token = bridge
    owner = f"base44-{uuid4().hex}"

    with factory() as session:
        assert get_owner_entries(session, owner) == []

    status_response = get_status(
        client,
        token,
        owner,
    )

    assert status_response.status_code == 200
    assert status_response.json()["count"] == 0
    assert status_response.json()["real_time_monitored"] == 0


@pytest.mark.integration
def test_missing_hmac_signature_is_rejected(
    bridge,
    test_wallets,
):
    client, _, token = bridge
    owner = f"base44-{uuid4().hex}"

    response = client.get(
        "/service/watchlist/status",
        params={"owner_id": owner},
        headers={
            "Authorization": f"Bearer {token}",
        },
    )

    assert response.status_code == 401


@pytest.mark.integration
def test_cross_owner_signature_is_rejected(
    bridge,
    test_wallets,
):
    client, _, token = bridge

    owner = f"base44-{uuid4().hex}"
    other_owner = f"base44-{uuid4().hex}"

    path = "/service/watchlist/status"

    headers = signed_headers(
        token,
        owner,
        "GET",
        path,
        {"owner_id": owner},
    )

    response = client.get(
        path,
        params={"owner_id": other_owner},
        headers=headers,
    )

    assert response.status_code == 401
