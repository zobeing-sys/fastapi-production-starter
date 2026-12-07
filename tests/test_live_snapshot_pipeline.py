"""
FomoCopy V1 - PostgreSQL live snapshot interruption tests.

Uses only the repository's guarded, isolated CI PostgreSQL database.
Hyperliquid /info failures are mocked; no public network calls are made.

NO PRODUCTION DATABASE WRITES.
NO MONITORING AUTHORIZATION CHANGES.
NO SIGNING.
NO ORDER EXECUTION.
NO FUNDS MOVEMENT.
"""

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from urllib.error import URLError
from uuid import uuid4

import pytest
from sqlalchemy import delete, func, select, text

from app.db.session import (
    create_engine_from_settings,
    create_session_factory,
)
from app.models.trader_candidate import TraderCandidate
from app.models.trader_position_event import TraderPositionEvent
from app.models.trader_position_monitor_state import (
    TraderPositionMonitorState,
)
from app.models.trader_position_snapshot import (
    TraderPositionSnapshot,
)
from app.services import hyperliquid_account_state as hyperliquid
from app.services.hyperliquid_account_state import (
    AccountSnapshot,
    PublicPosition,
    fetch_account_snapshot,
)
from app.services.position_snapshot_processor import (
    process_account_snapshot,
)


@pytest.fixture
def live_test_session(migrated_postgres):
    """Use only the disposable PostgreSQL supplied by conftest.py."""

    engine = create_engine_from_settings(migrated_postgres)
    factory = create_session_factory(engine)
    session = factory()

    try:
        yield session
    finally:
        session.rollback()
        session.close()
        engine.dispose()


class MockResponse:
    def __init__(self, body: bytes, status: int = 200):
        self.body = body
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self, _limit: int) -> bytes:
        return self.body


def create_test_candidate(session):
    wallet = "0x" + uuid4().hex + uuid4().hex[:8]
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
                'Snapshot Interruption Test'
            )
            """
        ),
        {
            "id": trader_id,
            "wallet": wallet,
        },
    )

    session.flush()

    return trader_id, wallet


def make_snapshot(wallet, *, observed_at, size="2"):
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
        observed_at=observed_at,
    )


def baseline_state(session, trader_id):
    """Capture stable row identity and values, including snapshot PK."""

    rows = session.execute(
        select(TraderPositionSnapshot)
        .where(
            TraderPositionSnapshot.trader_candidate_id == trader_id
        )
        .order_by(TraderPositionSnapshot.asset)
    ).scalars()

    return tuple(
        (
            row.id,
            row.asset,
            row.side,
            row.size,
            row.entry_price,
            row.source_event_at,
            row.observed_at,
        )
        for row in rows
    )


def event_count(session, trader_id):
    return session.scalar(
        select(func.count())
        .select_from(TraderPositionEvent)
        .where(
            TraderPositionEvent.trader_candidate_id == trader_id
        )
    )


def observe_with_fetch(session, wallet):
    """Process only a successfully fetched public snapshot."""

    snapshot = fetch_account_snapshot(wallet)

    return process_account_snapshot(session, snapshot)


@pytest.mark.integration
@pytest.mark.parametrize(
    ("failure", "message"),
    [
        ("unavailable", "account state unavailable"),
        ("malformed_json", "Invalid Hyperliquid JSON"),
        ("timeout", "account state unavailable"),
    ],
)
def test_hyperliquid_interruption_preserves_postgres_baseline(
    live_test_session,
    monkeypatch,
    failure,
    message,
):
    session = live_test_session
    trader_id, wallet = create_test_candidate(session)

    observed_at = datetime.now(UTC)
    initial = make_snapshot(wallet, observed_at=observed_at)

    initialized = process_account_snapshot(session, initial)
    session.flush()

    assert initialized["initialized"] is True
    assert initialized["position_count"] == 1

    baseline_before = baseline_state(session, trader_id)

    assert len(baseline_before) == 1
    assert event_count(session, trader_id) == 0

    def unavailable(*_args, **_kwargs):
        raise URLError("mocked /info outage")

    def timeout(*_args, **_kwargs):
        raise TimeoutError("mocked /info timeout")

    if failure == "unavailable":
        monkeypatch.setattr(
            hyperliquid,
            "urlopen",
            unavailable,
        )

    elif failure == "timeout":
        monkeypatch.setattr(
            hyperliquid,
            "urlopen",
            timeout,
        )

    else:
        monkeypatch.setattr(
            hyperliquid,
            "urlopen",
            lambda *_args, **_kwargs: MockResponse(
                b"{ malformed json"
            ),
        )

    with pytest.raises(RuntimeError, match=message):
        observe_with_fetch(session, wallet)

    session.flush()

    assert baseline_state(session, trader_id) == baseline_before
    assert event_count(session, trader_id) == 0

    assert session.scalar(
        select(func.count())
        .select_from(TraderPositionEvent)
        .where(
            TraderPositionEvent.trader_candidate_id == trader_id,
            TraderPositionEvent.event_type == "FULL_CLOSE",
        )
    ) == 0

    assert session.scalar(
        select(func.count())
        .select_from(TraderPositionMonitorState)
        .where(
            TraderPositionMonitorState.trader_candidate_id == trader_id
        )
    ) == 1


@pytest.mark.integration
def test_valid_snapshot_recovers_without_duplicate_or_close_events(
    live_test_session,
    monkeypatch,
):
    session = live_test_session
    trader_id, wallet = create_test_candidate(session)

    initial_time = datetime.now(UTC)
    initial = make_snapshot(wallet, observed_at=initial_time)

    initialized = process_account_snapshot(session, initial)
    session.flush()

    baseline_before = baseline_state(session, trader_id)

    assert initialized["initialized"] is True
    assert len(baseline_before) == 1

    recovered_time = initial_time + timedelta(seconds=1)

    monkeypatch.setattr(
        hyperliquid,
        "utc_now",
        lambda: recovered_time,
    )

    valid_payload = {
        "assetPositions": [
            {
                "position": {
                    "coin": "BTC",
                    "szi": "2",
                    "entryPx": "50000",
                }
            }
        ]
    }

    monkeypatch.setattr(
        hyperliquid,
        "urlopen",
        lambda *_args, **_kwargs: MockResponse(
            json.dumps(valid_payload).encode("utf-8")
        ),
    )

    result = observe_with_fetch(session, wallet)
    session.flush()

    assert result["initialized"] is False
    assert result["events_created"] == 0
    assert result["position_count"] == 1

    recovered_baseline = baseline_state(session, trader_id)

    assert len(recovered_baseline) == 1
    assert recovered_baseline[0][1:5] == baseline_before[0][1:5]
    assert recovered_baseline[0][6] == recovered_time

    assert event_count(session, trader_id) == 0

    assert session.scalar(
        select(func.count())
        .select_from(TraderPositionEvent)
        .where(
            TraderPositionEvent.trader_candidate_id == trader_id,
            TraderPositionEvent.event_type == "FULL_CLOSE",
        )
    ) == 0

    replay = process_account_snapshot(
        session,
        AccountSnapshot(
            wallet=wallet,
            positions=(
                PublicPosition(
                    asset="BTC",
                    side="LONG",
                    size=Decimal("2"),
                    entry_price=Decimal("50000"),
                ),
            ),
            source_time_ms=None,
            observed_at=recovered_time,
        ),
    )

    assert replay["observation_status"] == "REJECTED_STALE"
    assert event_count(session, trader_id) == 0


@pytest.mark.integration
def test_processing_failure_rolls_back_events_and_snapshot_replacement(
    live_test_session,
):
    session = live_test_session
    trader_id, wallet = create_test_candidate(session)

    initial_time = datetime.now(UTC)
    initial = make_snapshot(wallet, observed_at=initial_time)

    process_account_snapshot(session, initial)
    session.commit()

    baseline_before = baseline_state(session, trader_id)

    assert len(baseline_before) == 1

    # A valid empty snapshot would normally produce FULL_CLOSE.
    # Force a failure to verify atomic transaction rollback.

    closing_snapshot = AccountSnapshot(
        wallet=wallet,
        positions=(),
        source_time_ms=None,
        observed_at=initial_time + timedelta(seconds=1),
    )

    with pytest.raises(
        RuntimeError,
        match="forced processing failure",
    ):
        process_account_snapshot(session, closing_snapshot)

        raise RuntimeError("forced processing failure")

    session.rollback()

    assert baseline_state(session, trader_id) == baseline_before
    assert event_count(session, trader_id) == 0

    assert session.scalar(
        select(func.count())
        .select_from(TraderPositionEvent)
        .where(
            TraderPositionEvent.trader_candidate_id == trader_id,
            TraderPositionEvent.event_type == "FULL_CLOSE",
        )
    ) == 0

    # Remove committed test data from isolated CI PostgreSQL.

    session.execute(
        delete(TraderCandidate).where(
            TraderCandidate.id == trader_id
        )
    )

    session.commit()


@pytest.mark.integration
def test_position_size_change_survives_interruption_and_session_reopen(
    live_test_session,
):
    session = live_test_session
    engine = session.get_bind()
    session_factory = create_session_factory(engine)
    trader_id, wallet = create_test_candidate(session)
    initial_time = datetime.now(UTC)

    try:
        initialized = process_account_snapshot(
            session,
            make_snapshot(wallet, observed_at=initial_time, size="2"),
        )
        assert initialized["initialized"] is True
        assert initialized["position_count"] == 1

        original_baseline = baseline_state(session, trader_id)
        assert len(original_baseline) == 1
        assert original_baseline[0][3] == Decimal("2")
        assert event_count(session, trader_id) == 0

        # Commit the baseline and close the first session, as on restart.
        session.commit()
        session.close()

        # The interruption has no database writer: verify the committed
        # baseline is still present from an independent PostgreSQL session.
        session = session_factory()
        assert baseline_state(session, trader_id) == original_baseline
        assert event_count(session, trader_id) == 0
        session.close()

        # A newer genuine size change must reconcile from the durable baseline.
        session = session_factory()
        changed_time = initial_time + timedelta(seconds=10)
        changed = process_account_snapshot(
            session,
            make_snapshot(wallet, observed_at=changed_time, size="3"),
        )
        assert changed["initialized"] is False
        assert changed["events_created"] == 1
        assert changed["position_count"] == 1

        updated_baseline = baseline_state(session, trader_id)
        assert len(updated_baseline) == 1
        assert updated_baseline[0][1:5] == (
            "BTC",
            "LONG",
            Decimal("3"),
            Decimal("50000"),
        )
        assert updated_baseline[0][6] == changed_time

        events = session.execute(
            select(TraderPositionEvent).where(
                TraderPositionEvent.trader_candidate_id == trader_id
            )
        ).scalars().all()
        assert len(events) == 1
        assert events[0].event_type == "INCREASE"
        assert events[0].asset == "BTC"
        assert events[0].previous_size == Decimal("2")
        assert events[0].current_size == Decimal("3")

        # Event and replacement baseline are committed in the same transaction.
        session.commit()
        session.close()

        session = session_factory()
        persisted_baseline = baseline_state(session, trader_id)
        assert persisted_baseline == updated_baseline
        assert event_count(session, trader_id) == 1

        persisted_event = session.execute(
            select(TraderPositionEvent).where(
                TraderPositionEvent.trader_candidate_id == trader_id
            )
        ).scalar_one()
        assert persisted_event.event_type == "INCREASE"
        assert persisted_event.previous_size == Decimal("2")
        assert persisted_event.current_size == Decimal("3")

        # Replaying the same observation is stale and cannot duplicate the event.
        replay = process_account_snapshot(
            session,
            make_snapshot(wallet, observed_at=changed_time, size="3"),
        )
        assert replay["observation_status"] == "REJECTED_STALE"
        assert replay["events_created"] == 0
        assert event_count(session, trader_id) == 1
        assert baseline_state(session, trader_id) == persisted_baseline

        # A chronologically older observation with different data is rejected.
        stale = process_account_snapshot(
            session,
            make_snapshot(
                wallet,
                observed_at=initial_time + timedelta(seconds=5),
                size="1",
            ),
        )
        assert stale["observation_status"] == "REJECTED_STALE"
        assert stale["events_created"] == 0
        assert event_count(session, trader_id) == 1
        assert baseline_state(session, trader_id) == persisted_baseline
    finally:
        session.close()
        cleanup_session = session_factory()
        cleanup_session.execute(
            delete(TraderCandidate).where(
                TraderCandidate.id == trader_id
            )
        )
        cleanup_session.commit()
        cleanup_session.close()


@pytest.mark.integration
def test_valid_full_close_is_detected_but_failed_reads_are_not(
    live_test_session,
    monkeypatch,
):
    session = live_test_session
    engine = session.get_bind()
    session_factory = create_session_factory(engine)
    trader_id, wallet = create_test_candidate(session)
    initial_time = datetime.now(UTC)

    try:
        process_account_snapshot(
            session,
            make_snapshot(wallet, observed_at=initial_time),
        )
        session.commit()
        session.close()

        session = session_factory()
        open_baseline = baseline_state(session, trader_id)
        assert len(open_baseline) == 1

        def unavailable(*_args, **_kwargs):
            raise URLError("mocked /info outage")

        monkeypatch.setattr(hyperliquid, "urlopen", unavailable)
        with pytest.raises(RuntimeError, match="account state unavailable"):
            observe_with_fetch(session, wallet)
        assert baseline_state(session, trader_id) == open_baseline
        assert event_count(session, trader_id) == 0

        monkeypatch.setattr(
            hyperliquid,
            "urlopen",
            lambda *_args, **_kwargs: MockResponse(b"{ malformed json"),
        )
        with pytest.raises(RuntimeError, match="Invalid Hyperliquid JSON"):
            observe_with_fetch(session, wallet)
        assert baseline_state(session, trader_id) == open_baseline
        assert event_count(session, trader_id) == 0

        assert session.scalar(
            select(func.count())
            .select_from(TraderPositionEvent)
            .where(
                TraderPositionEvent.trader_candidate_id == trader_id,
                TraderPositionEvent.event_type == "FULL_CLOSE",
            )
        ) == 0

        # Only a successfully formed, newer empty account snapshot closes it.
        closed_time = initial_time + timedelta(seconds=10)
        closure = process_account_snapshot(
            session,
            AccountSnapshot(
                wallet=wallet,
                positions=(),
                source_time_ms=None,
                observed_at=closed_time,
            ),
        )
        assert closure["initialized"] is False
        assert closure["events_created"] == 1
        assert closure["position_count"] == 0
        assert baseline_state(session, trader_id) == ()

        close_event = session.execute(
            select(TraderPositionEvent).where(
                TraderPositionEvent.trader_candidate_id == trader_id
            )
        ).scalar_one()
        assert close_event.event_type == "FULL_CLOSE"
        assert close_event.previous_size == Decimal("2")
        assert close_event.current_size == Decimal("0")

        session.commit()
        session.close()

        session = session_factory()
        assert baseline_state(session, trader_id) == ()
        persisted_close = session.execute(
            select(TraderPositionEvent).where(
                TraderPositionEvent.trader_candidate_id == trader_id
            )
        ).scalar_one()
        assert persisted_close.event_type == "FULL_CLOSE"
        assert event_count(session, trader_id) == 1
    finally:
        session.close()
        cleanup_session = session_factory()
        cleanup_session.execute(
            delete(TraderCandidate).where(
                TraderCandidate.id == trader_id
            )
        )
        cleanup_session.commit()
        cleanup_session.close()
