"""
FomoCopy V1 - Day-1 Live Snapshot Pipeline Test.

Real Hyperliquid public API.
Isolated CI PostgreSQL database only.

NO PRODUCTION DATABASE WRITES.
NO MONITORING AUTHORIZATION CHANGES.
NO SIGNING.
NO ORDER EXECUTION.
NO FUNDS MOVEMENT.
"""

import os
from uuid import uuid4

import pytest
from sqlalchemy import func, select, text

from app.db.session import (
    create_engine_from_settings,
    create_session_factory,
)
from app.models.trader_position_event import TraderPositionEvent
from app.models.trader_position_monitor_state import (
    TraderPositionMonitorState,
)
from app.models.trader_position_snapshot import (
    TraderPositionSnapshot,
)
from app.services.hyperliquid_account_state import (
    fetch_account_snapshot,
)
from app.services.position_snapshot_processor import (
    process_account_snapshot,
)


@pytest.fixture
def live_test_session(migrated_postgres):
    engine = create_engine_from_settings(migrated_postgres)
    factory = create_session_factory(engine)
    session = factory()

    try:
        yield session
    finally:
        session.rollback()
        session.close()
        engine.dispose()


def get_test_wallet():
    wallet = os.getenv(
        "TEST_LIVE_HYPERLIQUID_WALLET",
        "",
    ).strip().lower()

    if not wallet:
        pytest.skip(
            "Live Hyperliquid test wallet not configured"
        )

    if (
        len(wallet) != 42
        or not wallet.startswith("0x")
    ):
        pytest.fail("Invalid test wallet configuration")

    try:
        int(wallet[2:], 16)
    except ValueError:
        pytest.fail("Invalid hexadecimal wallet address")

    return wallet


def create_test_candidate(session, wallet):
    trader_id = uuid4()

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
                'Live Snapshot Test'
            )
            """
        ),
        {
            "id": trader_id,
            "wallet": wallet,
        },
    )

    session.flush()

    return trader_id


def count_rows(session, model, trader_id):
    return session.scalar(
        select(func.count())
        .select_from(model)
        .where(
            model.trader_candidate_id == trader_id
        )
    )


@pytest.mark.integration
def test_live_hyperliquid_snapshot_pipeline(
    live_test_session,
):
    session = live_test_session

    wallet = get_test_wallet()

    # Fetch real public data before writing anything.
    snapshot = fetch_account_snapshot(wallet)

    assert snapshot.wallet.lower() == wallet

    if not snapshot.positions:
        pytest.skip(
            "Test wallet currently has no open positions"
        )

    trader_id = create_test_candidate(
        session,
        wallet,
    )

    # First observation initializes the baseline.
    first = process_account_snapshot(
        session,
        snapshot,
    )

    session.flush()

    assert first["initialized"] is True
    assert first["events_created"] == 0
    assert first["position_count"] > 0

    snapshot_count = count_rows(
        session,
        TraderPositionSnapshot,
        trader_id,
    )

    assert snapshot_count > 0

    monitor_count = count_rows(
        session,
        TraderPositionMonitorState,
        trader_id,
    )

    assert monitor_count == 1

    event_count = count_rows(
        session,
        TraderPositionEvent,
        trader_id,
    )

    assert event_count == 0

    # Replaying the identical observation must not
    # create duplicate position events.
    second = process_account_snapshot(
        session,
        snapshot,
    )

    session.flush()

    assert second["events_created"] == 0

    assert count_rows(
        session,
        TraderPositionEvent,
        trader_id,
    ) == 0

    # Explicit rollback protects the isolated database.
    session.rollback()

    assert count_rows(
        session,
        TraderPositionSnapshot,
        trader_id,
    ) == 0

    assert count_rows(
        session,
        TraderPositionEvent,
        trader_id,
    ) == 0

    assert count_rows(
        session,
        TraderPositionMonitorState,
        trader_id,
    ) == 0
