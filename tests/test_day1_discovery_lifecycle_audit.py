"""Day-1 remediation: Unfollow revocation, source-event versioning,
duplicate audit, Follow/Watchlist audit, Top 100 scheduled refresh and
backfill evidence.

PostgreSQL tests use only the guarded, disposable TEST_DATABASE_URL.
Hyperliquid and Nansen are never contacted: every network read is replaced
by a local fake, and tests assert it is not called where it must not be.
FOLLOW != MONITORING != TRADING. No orders, no signing, no funds movement.
"""

from __future__ import annotations

import hashlib
import hmac
import inspect
import json
import threading
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import Mock
from urllib.parse import urlencode
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import delete, select, text

from app.api.routes.traders import router as traders_router
from app.api.routes.watchlist import router as watchlist_router
from app.core.config import get_settings
from app.db.session import create_engine_from_settings, create_session_factory
from app.models.trader_candidate import TraderCandidate
from app.models.trader_discovery_refresh import TraderDiscoveryRefresh
from app.models.trader_follow import PRIMARY_OWNER_ID, TraderFollow
from app.models.trader_metrics_snapshot import TraderMetricsSnapshot
from app.models.trader_position_backfill import TraderPositionBackfill
from app.models.trader_position_event import TraderPositionEvent
from app.models.trader_position_monitor_state import TraderPositionMonitorState
from app.models.trader_position_snapshot import TraderPositionSnapshot
from app.models.trader_watchlist import TraderWatchlist
from app.services import trader_discovery
from app.services.hyperliquid_account_state import AccountSnapshot, PublicPosition
from app.services.position_backfill_recovery import recover_positions
from app.services.position_event_detector import SOURCE_NORMALIZATION_VERSION
from app.services.position_snapshot_processor import process_account_snapshot
from app.services.trader_follow import follow_trader, unfollow_trader
from app.services.trader_watchlist_service import (
    WatchlistConsentRequired,
    request_monitoring,
)
from app.workers import position_monitor_worker as worker
from app.workers import trader_discovery_worker

GRANTED_AT = datetime(2026, 1, 1, tzinfo=UTC)
SIGNING_SECRET = (
    "fomocopy-discovery-lifecycle-test-secret-not-for-production-1234"
)
TOKEN = "discovery-lifecycle-test-token-1234567890"


# ---------------------------------------------------------------------------
# Fixtures and helpers
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def reset_lock_flag():
    worker.LOCK_LOST.clear()
    yield
    worker.LOCK_LOST.clear()


@pytest.fixture
def factory(migrated_postgres):
    engine = create_engine_from_settings(migrated_postgres)
    try:
        yield create_session_factory(engine)
    finally:
        engine.dispose()


@pytest.fixture
def held_worker_lock(factory):
    """Hold the real position-worker advisory lock on its own connection."""
    engine = factory.kw["bind"]
    connection = engine.connect()
    pid = connection.execute(text("SELECT pg_backend_pid()")).scalar_one()
    acquired = connection.execute(
        text("SELECT pg_try_advisory_lock(:key)"), {"key": worker.LOCK_KEY}
    ).scalar_one()
    connection.commit()
    assert acquired is True
    try:
        yield pid
    finally:
        connection.execute(
            text("SELECT pg_advisory_unlock(:key)"), {"key": worker.LOCK_KEY}
        )
        connection.commit()
        connection.close()


def new_wallet() -> str:
    return "0x" + uuid4().hex + uuid4().hex[:8]


@pytest.fixture
def candidates(factory):
    """Create cached trader candidates; delete them (cascade) afterwards."""
    created: list[str] = []

    def add(source: str = "lifecycle_audit_test") -> str:
        wallet = new_wallet()
        with factory.begin() as session:
            session.add(
                TraderCandidate(
                    wallet_address=wallet,
                    source=source,
                    display_label="Lifecycle audit test",
                )
            )
        created.append(wallet)
        return wallet

    yield add

    if created:
        with factory.begin() as session:
            ids = select(TraderCandidate.id).where(
                TraderCandidate.wallet_address.in_(created)
            )
            session.execute(
                delete(TraderPositionBackfill).where(
                    TraderPositionBackfill.trader_candidate_id.in_(ids)
                )
            )
            session.execute(
                delete(TraderCandidate).where(
                    TraderCandidate.wallet_address.in_(created)
                )
            )
            session.execute(
                text("DELETE FROM audit_events WHERE target = ANY(:t)"),
                {"t": created},
            )


def add_watch(
    factory,
    owner: str,
    wallet: str,
    *,
    status: str = "ACTIVE",
    slot: int | None = 1,
    consent: bool = True,
) -> None:
    with factory.begin() as session:
        candidate = session.execute(
            select(TraderCandidate).where(TraderCandidate.wallet_address == wallet)
        ).scalar_one()
        session.add(
            TraderWatchlist(
                owner_id=owner,
                trader_candidate_id=candidate.id,
                wallet_address=wallet,
                status=status,
                slot_number=slot,
                monitoring_authorized=consent,
                consent_granted_at=GRANTED_AT if consent else None,
                consent_revoked_at=None,
                requested_at=GRANTED_AT,
                activated_at=GRANTED_AT if status == "ACTIVE" else None,
                last_heartbeat_at=(
                    datetime.now(UTC) if status == "ACTIVE" else None
                ),
                last_state_change_at=GRANTED_AT,
            )
        )


def watch(factory, owner: str, wallet: str) -> TraderWatchlist:
    with factory() as session:
        return session.execute(
            select(TraderWatchlist).where(
                TraderWatchlist.owner_id == owner,
                TraderWatchlist.wallet_address == wallet,
            )
        ).scalar_one()


def follow_row(factory, wallet: str) -> TraderFollow:
    with factory() as session:
        return session.execute(
            select(TraderFollow)
            .join(
                TraderCandidate,
                TraderCandidate.id == TraderFollow.trader_candidate_id,
            )
            .where(TraderCandidate.wallet_address == wallet)
        ).scalar_one()


def audits(factory, target: str, action: str | None = None) -> list[dict]:
    query = (
        "SELECT actor_type, actor_id, action, before_state, after_state "
        "FROM audit_events WHERE target = :target"
    )
    params = {"target": target}
    if action:
        query += " AND action = :action"
        params["action"] = action
    with factory() as session:
        return [
            dict(row)
            for row in session.execute(
                text(query + " ORDER BY id"), params
            ).mappings()
        ]


def snapshot_for(wallet: str, size: str = "1", at: datetime | None = None):
    at = at or datetime.now(UTC)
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
        observed_at=at,
    )


def _run(target, errors, done=None):
    def wrapped():
        try:
            target()
        except BaseException as exc:  # noqa: BLE001 - surfaced by the test
            errors.append(exc)
        finally:
            if done is not None:
                done.set()

    thread = threading.Thread(target=wrapped, daemon=True)
    thread.start()
    return thread


def sign(owner: str, method: str, path: str, params: dict) -> dict:
    timestamp = str(int(time.time()))
    path_and_query = f"{path}?{urlencode(params)}" if params else path
    message = "\n".join(["v1", method, path_and_query, owner, timestamp])
    signature = hmac.new(
        SIGNING_SECRET.encode(), message.encode(), hashlib.sha256
    ).hexdigest()
    return {
        "Authorization": f"Bearer {TOKEN}",
        "X-Owner-Id": owner,
        "X-Owner-Timestamp": timestamp,
        "X-Owner-Signature": signature,
    }


@pytest.fixture
def api(migrated_postgres):
    engine = create_engine_from_settings(migrated_postgres)
    application = FastAPI()
    application.state.engine = engine
    application.state.session_factory = create_session_factory(engine)
    application.state.settings = get_settings().model_copy(
        update={
            "backend_service_token": TOKEN,
            "watchlist_signing_secret": SIGNING_SECRET,
        }
    )
    application.include_router(traders_router)
    application.include_router(watchlist_router)
    client = TestClient(application)
    try:
        yield client
    finally:
        client.close()
        engine.dispose()


# ---------------------------------------------------------------------------
# Task 1 - Unfollow revokes the owner's monitoring consent
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_unfollow_revokes_consent_releasing_until_worker_confirms(
    factory, candidates, held_worker_lock, monkeypatch
):
    wallet = candidates()
    owner = f"owner-{uuid4().hex}"
    add_watch(factory, owner, wallet, slot=3)
    with factory.begin() as session:
        follow_trader(session, wallet)

    fetch = Mock(side_effect=AssertionError("observed after revocation"))
    monkeypatch.setattr(worker, "fetch_account_snapshot", fetch)

    with factory.begin() as session:
        result = unfollow_trader(session, wallet, monitoring_owner_id=owner)

    assert result["changed"] is True
    assert result["monitoring_release"]["result"] == "REVOKED"
    assert result["monitoring_release"]["release_requested"] is True
    assert result["monitoring_release"]["slot_held_until_worker_confirms"]

    # History preserved; consent revoked; slot still held while RELEASING.
    relationship = follow_row(factory, wallet)
    assert relationship.status == "UNFOLLOWED"
    assert relationship.followed_at is not None
    stored = watch(factory, owner, wallet)
    assert stored.status == "RELEASING"
    assert stored.slot_number == 3
    assert stored.monitoring_authorized is False
    assert stored.consent_revoked_at is not None
    assert stored.released_at is None

    # Revocation stops observation immediately.
    assert worker.observe_one(factory, owner, wallet)["observation_status"] == (
        "SKIPPED_NOT_AUTHORIZED"
    )

    # Only the authoritative worker frees the slot.
    released = worker.release_one(
        factory, owner, wallet, lock_backend_pid=held_worker_lock
    )
    assert released["release_status"] == "RELEASED"
    stored = watch(factory, owner, wallet)
    assert stored.status == "RELEASED"
    assert stored.slot_number is None
    assert stored.monitoring_authorized is False
    fetch.assert_not_called()

    actions = [a["action"] for a in audits(factory, wallet)]
    assert actions == [
        "TRADER_FOLLOWED",
        "MONITORING_CONSENT_REVOKED",
        "TRADER_UNFOLLOWED",
        "WATCHLIST_SLOT_RELEASED",
    ]
    slot_released = audits(factory, wallet, "WATCHLIST_SLOT_RELEASED")[0]
    assert slot_released["before_state"] == {
        "status": "RELEASING",
        "slot_number": 3,
    }
    assert slot_released["actor_id"] == "position-monitor-primary"


@pytest.mark.integration
def test_unfollow_never_restores_consent_and_follow_never_grants_it(
    factory, candidates, held_worker_lock
):
    wallet = candidates()
    owner = f"owner-{uuid4().hex}"
    add_watch(factory, owner, wallet)
    with factory.begin() as session:
        follow_trader(session, wallet)
    with factory.begin() as session:
        unfollow_trader(session, wallet, monitoring_owner_id=owner)
    worker.release_one(factory, owner, wallet, lock_backend_pid=held_worker_lock)

    # Repeat Unfollow: idempotent, no new state change.
    with factory.begin() as session:
        again = unfollow_trader(session, wallet, monitoring_owner_id=owner)
    assert again["changed"] is False
    assert again["monitoring_release"]["result"] == "ALREADY_REVOKED"

    # Following again does not restore consent or monitoring.
    with factory.begin() as session:
        follow_trader(session, wallet)
    stored = watch(factory, owner, wallet)
    assert stored.status == "RELEASED"
    assert stored.monitoring_authorized is False
    assert stored.consent_revoked_at is not None
    with pytest.raises(WatchlistConsentRequired):
        with factory.begin() as session:
            request_monitoring(session, owner_id=owner, wallet=wallet)


@pytest.mark.integration
def test_unfollow_never_stops_another_owners_monitoring(factory, candidates):
    wallet = candidates()
    other_wallet = candidates()
    unfollowing_owner = f"owner-{uuid4().hex}"
    other_owner = f"owner-{uuid4().hex}"
    # Another owner holds consent for the same trader (no shared slot) and
    # actively monitors a different trader.
    add_watch(factory, unfollowing_owner, wallet, slot=1)
    add_watch(factory, other_owner, wallet, status="AVAILABLE", slot=None)
    add_watch(factory, other_owner, other_wallet, slot=1)
    with factory.begin() as session:
        follow_trader(session, wallet)

    with factory.begin() as session:
        unfollow_trader(session, wallet, monitoring_owner_id=unfollowing_owner)

    assert watch(factory, unfollowing_owner, wallet).status == "RELEASING"
    untouched = watch(factory, other_owner, wallet)
    assert untouched.monitoring_authorized is True
    assert untouched.consent_revoked_at is None
    assert untouched.status == "AVAILABLE"
    active = watch(factory, other_owner, other_wallet)
    assert active.status == "ACTIVE"
    assert active.monitoring_authorized is True


@pytest.mark.integration
def test_unfollow_without_owner_only_revokes_the_follow_owner(
    factory, candidates
):
    wallet = candidates()
    other_owner = f"owner-{uuid4().hex}"
    add_watch(factory, other_owner, wallet)
    with factory.begin() as session:
        follow_trader(session, wallet)
        result = unfollow_trader(session, wallet)

    assert result["monitoring_release"] == {
        "owner_id": PRIMARY_OWNER_ID,
        "result": "NO_WATCHLIST_ENTRY",
        "consent_revoked": False,
        "release_requested": False,
    }
    stored = watch(factory, other_owner, wallet)
    assert stored.status == "ACTIVE"
    assert stored.monitoring_authorized is True


@pytest.mark.integration
def test_unfollow_waits_for_inflight_observation_then_stops_monitoring(
    factory, candidates, held_worker_lock, monkeypatch
):
    """Concurrent Unfollow and monitoring.

    observe_one holds the owner advisory lock while persisting; the Unfollow
    revocation takes the same lock, so it commits only after the in-flight
    observation, and no observation can persist after it.
    """
    wallet = candidates()
    owner = f"owner-{uuid4().hex}"
    add_watch(factory, owner, wallet)
    with factory.begin() as session:
        follow_trader(session, wallet)
    monkeypatch.setattr(worker, "fetch_account_snapshot", snapshot_for)

    persisting = threading.Event()
    allow_commit = threading.Event()
    unfollow_done = threading.Event()
    errors: list[BaseException] = []
    real_process = worker.process_account_snapshot

    def held_process(session, snapshot):
        result = real_process(session, snapshot)
        persisting.set()
        if not allow_commit.wait(timeout=5):
            raise AssertionError("test did not release the observation")
        return result

    monkeypatch.setattr(worker, "process_account_snapshot", held_process)
    observer = _run(lambda: worker.observe_one(factory, owner, wallet), errors)
    assert persisting.wait(timeout=5)

    def do_unfollow():
        with factory.begin() as session:
            unfollow_trader(session, wallet, monitoring_owner_id=owner)

    unfollower = _run(do_unfollow, errors, unfollow_done)
    try:
        assert not unfollow_done.wait(timeout=0.25)
        assert watch(factory, owner, wallet).status == "ACTIVE"
    finally:
        allow_commit.set()
    observer.join(timeout=5)
    unfollower.join(timeout=5)
    assert errors == []

    stored = watch(factory, owner, wallet)
    assert stored.status == "RELEASING"
    assert stored.monitoring_authorized is False
    monkeypatch.setattr(worker, "process_account_snapshot", real_process)
    assert worker.observe_one(factory, owner, wallet)["observation_status"] == (
        "SKIPPED_NOT_AUTHORIZED"
    )


@pytest.mark.integration
def test_unfollow_api_requires_owner_signature_for_owner_revocation(
    api, factory, candidates
):
    wallet = candidates()
    owner = f"owner-{uuid4().hex}"
    add_watch(factory, owner, wallet)
    with factory.begin() as session:
        follow_trader(session, wallet)
    path = f"/service/traders/{wallet}/follow"

    unsigned = api.delete(
        path,
        params={"owner_id": owner},
        headers={"Authorization": f"Bearer {TOKEN}"},
    )
    assert unsigned.status_code in (401, 403)
    assert watch(factory, owner, wallet).status == "ACTIVE"
    assert follow_row(factory, wallet).status == "FOLLOWED"

    params = {"owner_id": owner}
    response = api.delete(
        path, params=params, headers=sign(owner, "DELETE", path, params)
    )
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "UNFOLLOWED"
    assert body["monitoring_release"]["release_requested"] is True
    assert body["trading"] == "disabled"
    assert watch(factory, owner, wallet).status == "RELEASING"


# ---------------------------------------------------------------------------
# Tasks 2 and 3 - source-event versioning and DUPLICATE_IGNORED
# ---------------------------------------------------------------------------


def _baseline(factory, wallet, checkpoint, size="1"):
    with factory.begin() as session:
        candidate = session.execute(
            select(TraderCandidate).where(TraderCandidate.wallet_address == wallet)
        ).scalar_one()
        session.add(
            TraderPositionSnapshot(
                trader_candidate_id=candidate.id,
                wallet_address=wallet,
                asset="BTC",
                side="LONG",
                size=Decimal(size),
                entry_price=Decimal("100"),
                source="hyperliquid",
                observed_at=checkpoint,
            )
        )
        session.add(
            TraderPositionMonitorState(
                trader_candidate_id=candidate.id,
                wallet_address=wallet,
                baseline_initialized=True,
                last_observed_at=checkpoint,
                last_snapshot_at=checkpoint,
                state_version=1,
                state_hash="old",
                processing_status="OBSERVED",
            )
        )


def _events(factory, wallet):
    with factory() as session:
        return session.execute(
            select(TraderPositionEvent)
            .where(TraderPositionEvent.wallet_address == wallet)
            .order_by(TraderPositionEvent.created_at)
        ).scalars().all()


@pytest.mark.integration
def test_live_snapshot_event_is_versioned_without_fabricated_fill_data(
    factory, candidates
):
    wallet = candidates()
    t0 = datetime(2026, 12, 3, tzinfo=UTC)
    with factory.begin() as session:
        process_account_snapshot(session, snapshot_for(wallet, "1", t0))
    with factory.begin() as session:
        result = process_account_snapshot(
            session, snapshot_for(wallet, "2", t0 + timedelta(seconds=5))
        )
    assert result["events_created"] == 1
    assert result["duplicates_ignored"] == 0
    (event,) = _events(factory, wallet)
    assert event.event_type == "INCREASE"
    assert event.source_normalization_version == SOURCE_NORMALIZATION_VERSION
    assert event.processing_status == "APPLIED"
    # A snapshot diff has no fill, order or execution price.
    assert event.source_fill_id is None
    assert event.source_order_id is None
    assert event.detected_price is None


def _fill(identity, at, size="1", price="110", oid=None):
    raw = {"tid": identity, "px": price}
    if oid is not None:
        raw["oid"] = oid
    return {
        "identity": str(identity),
        "asset": "BTC",
        "side": "B",
        "size": Decimal(size),
        "price": Decimal(price),
        "timestamp": at,
        "raw": raw,
    }


@pytest.mark.integration
def test_backfill_event_versioning_duplicate_audit_and_run_evidence(
    factory, candidates
):
    wallet = candidates()
    checkpoint = datetime(2026, 12, 4, tzinfo=UTC)
    _baseline(factory, wallet, checkpoint)
    fill_at = checkpoint + timedelta(minutes=2)
    fills = [_fill(777, fill_at, oid=4242)]
    current = AccountSnapshot(
        wallet=wallet,
        positions=(PublicPosition("BTC", "LONG", Decimal("2"), Decimal("105")),),
        source_time_ms=None,
        observed_at=checkpoint + timedelta(minutes=5),
    )

    with factory.begin() as session:
        first = recover_positions(
            session, wallet, current,
            fills_reader=lambda *_: fills, match_entry_price=False,
        )
    assert first["completion_status"] == "RECOVERED"
    assert first["recovered_count"] == 1
    (event,) = _events(factory, wallet)
    assert event.source_normalization_version == SOURCE_NORMALIZATION_VERSION
    assert event.processing_status == "RECOVERED"
    assert event.source_fill_id == "777"
    assert event.source_order_id == "4242"
    assert event.detected_price == Decimal("110")

    with factory() as session:
        run = session.execute(
            select(TraderPositionBackfill).where(
                TraderPositionBackfill.source_wallet == wallet
            )
        ).scalar_one()
    assert run.started_at is not None
    assert run.completed_at >= run.started_at
    assert run.snapshots_processed == 1
    assert run.duplicates_ignored == 0
    assert run.state_before["positions"]["BTC"]["size"] == "1"
    assert run.state_after["positions"]["BTC"]["size"] == "2"
    assert run.state_after["matches_source"] is True
    assert run.reconciliation_result["matches_source"] is True

    # The same fill received again (reset checkpoint, new window): one
    # state effect, DUPLICATE_IGNORED recorded, no second event row.
    with factory.begin() as session:
        session.execute(
            delete(TraderPositionSnapshot).where(
                TraderPositionSnapshot.wallet_address == wallet
            )
        )
        session.execute(
            delete(TraderPositionMonitorState).where(
                TraderPositionMonitorState.wallet_address == wallet
            )
        )
    _baseline(factory, wallet, checkpoint + timedelta(seconds=1))
    with factory.begin() as session:
        second = recover_positions(
            session, wallet, current,
            fills_reader=lambda *_: fills, match_entry_price=False,
        )
    assert second["recovered_count"] == 0
    assert second["duplicates_ignored"] == 1
    assert len(_events(factory, wallet)) == 1
    (duplicate,) = audits(factory, str(event.id), "DUPLICATE_IGNORED")
    assert duplicate["after_state"]["processing_status"] == "DUPLICATE_IGNORED"
    assert duplicate["after_state"]["channel"] == "BACKFILL"
    assert duplicate["after_state"]["source_fill_id"] == "777"
    assert duplicate["after_state"]["original_event_id"] == str(event.id)
    with factory.begin() as session:
        session.execute(
            text("DELETE FROM audit_events WHERE target = :t"),
            {"t": str(event.id)},
        )


@pytest.mark.integration
def test_live_duplicate_records_duplicate_ignored_without_second_effect(
    factory, candidates
):
    wallet = candidates()
    t0 = datetime(2026, 12, 5, tzinfo=UTC)
    with factory.begin() as session:
        process_account_snapshot(session, snapshot_for(wallet, "1", t0))
    later = snapshot_for(wallet, "2", t0 + timedelta(seconds=5))
    with factory.begin() as session:
        process_account_snapshot(session, later)
    (event,) = _events(factory, wallet)

    # Re-deliver the same transition after the checkpoint was rewound.
    with factory.begin() as session:
        state = session.execute(
            select(TraderPositionMonitorState).where(
                TraderPositionMonitorState.wallet_address == wallet
            )
        ).scalar_one()
        state.last_observed_at = t0
        session.execute(
            text(
                "UPDATE trader_position_snapshots SET size = 1 "
                "WHERE wallet_address = :w"
            ),
            {"w": wallet},
        )
    redelivered = AccountSnapshot(
        wallet=wallet,
        positions=later.positions,
        source_time_ms=None,
        observed_at=later.observed_at,
    )
    with factory.begin() as session:
        result = process_account_snapshot(session, redelivered)
    assert result["events_created"] == 0
    assert result["duplicates_ignored"] == 1
    assert len(_events(factory, wallet)) == 1
    (duplicate,) = audits(factory, str(event.id), "DUPLICATE_IGNORED")
    assert duplicate["after_state"]["channel"] == "LIVE_SNAPSHOT"
    with factory.begin() as session:
        session.execute(
            text("DELETE FROM audit_events WHERE target = :t"),
            {"t": str(event.id)},
        )


# ---------------------------------------------------------------------------
# Task 4 - Follow / Watchlist audit
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_follow_and_slot_request_are_audited_without_secrets(
    api, factory, candidates
):
    wallet = candidates()
    owner = f"owner-{uuid4().hex}"
    with factory.begin() as session:
        follow_trader(session, wallet)
    body = {"owner_id": owner, "explicitly_authorized": True}
    raw = json.dumps(body, separators=(",", ":")).encode()
    path = f"/service/watchlist/{wallet}/request"
    timestamp = str(int(time.time()))
    message = "\n".join(
        ["v2", "POST", path, owner, timestamp, hashlib.sha256(raw).hexdigest()]
    )
    headers = {
        "Authorization": f"Bearer {TOKEN}",
        "X-Owner-Id": owner,
        "X-Owner-Timestamp": timestamp,
        "X-Owner-Signature": hmac.new(
            SIGNING_SECRET.encode(), message.encode(), hashlib.sha256
        ).hexdigest(),
        "X-Owner-Signature-Version": "v2",
        "Content-Type": "application/json",
    }
    response = api.post(path, content=raw, headers=headers)
    assert response.status_code == 200, response.text

    followed = audits(factory, wallet, "TRADER_FOLLOWED")[0]
    assert followed["actor_id"] == PRIMARY_OWNER_ID
    assert followed["after_state"]["monitoring_consent"] is False
    requested = audits(factory, wallet, "WATCHLIST_SLOT_REQUESTED")[0]
    assert requested["actor_type"] == "user"
    assert requested["actor_id"] == owner
    assert requested["after_state"]["status"] == "REQUESTED"

    journal = json.dumps(audits(factory, wallet))
    for secret in (SIGNING_SECRET, TOKEN, headers["X-Owner-Signature"]):
        assert secret not in journal


@pytest.mark.integration
def test_watchlist_full_attempt_is_audited_and_nothing_is_evicted(
    api, factory, candidates
):
    holders = [candidates() for _ in range(10)]
    extra = candidates()
    owner = f"owner-{uuid4().hex}"
    with factory() as session:
        used = session.execute(
            select(TraderWatchlist.wallet_address).where(
                TraderWatchlist.slot_number.is_not(None)
            )
        ).scalars().all()
    assert used == [], "capacity test needs an empty global watchlist"
    for index, wallet in enumerate(holders, start=1):
        add_watch(factory, f"holder-{uuid4().hex}", wallet, slot=index % 10 + 1)

    body = {"owner_id": owner, "explicitly_authorized": True}
    raw = json.dumps(body, separators=(",", ":")).encode()
    path = f"/service/watchlist/{extra}/request"
    timestamp = str(int(time.time()))
    message = "\n".join(
        ["v2", "POST", path, owner, timestamp, hashlib.sha256(raw).hexdigest()]
    )
    response = api.post(
        path,
        content=raw,
        headers={
            "Authorization": f"Bearer {TOKEN}",
            "X-Owner-Id": owner,
            "X-Owner-Timestamp": timestamp,
            "X-Owner-Signature": hmac.new(
                SIGNING_SECRET.encode(), message.encode(), hashlib.sha256
            ).hexdigest(),
            "X-Owner-Signature-Version": "v2",
            "Content-Type": "application/json",
        },
    )
    assert response.status_code == 409
    assert response.json()["detail"]["scope"] == "global"

    (attempt,) = audits(factory, extra, "WATCHLIST_FULL_ATTEMPT")
    assert attempt["actor_id"] == owner
    assert attempt["after_state"]["reason"] == "GLOBAL_CAPACITY_REACHED"
    assert attempt["after_state"]["global_reserved_wallets"] == 10
    assert attempt["after_state"]["silent_eviction"] is False
    # The rejected request stored no consent and evicted nobody.
    with factory() as session:
        assert session.execute(
            select(TraderWatchlist).where(TraderWatchlist.wallet_address == extra)
        ).first() is None
        held = session.execute(
            select(TraderWatchlist.wallet_address).where(
                TraderWatchlist.slot_number.is_not(None)
            )
        ).scalars().all()
    assert sorted(held) == sorted(holders)


# ---------------------------------------------------------------------------
# Task 5 - Top 100 / Nansen scheduled refresh
# ---------------------------------------------------------------------------


@pytest.fixture
def clean_refreshes(factory):
    def wipe():
        with factory.begin() as session:
            session.execute(
                delete(TraderDiscoveryRefresh).where(
                    TraderDiscoveryRefresh.source == trader_discovery.SOURCE
                )
            )

    wipe()
    yield
    wipe()


@pytest.fixture
def nansen_wallets(factory):
    created: list[str] = []
    yield created
    if created:
        with factory.begin() as session:
            session.execute(
                delete(TraderCandidate).where(
                    TraderCandidate.wallet_address.in_(created)
                )
            )


ENABLED_ENV = {
    "ENABLE_NANSEN_DISCOVERY": "true",
    "NANSEN_BUDGET_MANUALLY_CONFIRMED": "true",
    "NANSEN_DISCOVERY_CREDITS_PER_CALL": "5",
    "NANSEN_DISCOVERY_MAX_DAILY_CREDITS": "1000",
    "NANSEN_DISCOVERY_PAGE_SIZE": "40",
    "NANSEN_API_KEY": "test-key-never-sent",
    # Declared request limit for the shared rate-limit policy (synthetic).
    "NANSEN_MAX_REQUESTS_PER_MINUTE": "600",
}


def fake_pages(created: list[str], total: int, per_page_override=None):
    """Page reader that serves `total` synthetic leaderboard rows."""
    rows = []
    for index in range(total):
        wallet = new_wallet()
        created.append(wallet)
        row = {"trader_address": wallet, "total_pnl": str(1000 - index)}
        if index % 2 == 0:
            row["roi"] = "0.5"  # other metrics intentionally missing
        rows.append(row)
    calls: list[tuple[int, int]] = []

    def reader(api_key, page, per_page):
        assert api_key == ENABLED_ENV["NANSEN_API_KEY"]
        calls.append((page, per_page))
        size = per_page_override or per_page
        chunk = rows[(page - 1) * size: page * size]
        return chunk, page * size >= len(rows)

    return reader, calls


@pytest.mark.integration
def test_discovery_is_disabled_by_default_and_never_calls_nansen(
    factory, clean_refreshes
):
    reader = Mock(side_effect=AssertionError("Nansen called"))
    result = trader_discovery.run_discovery_once(
        factory.kw["bind"], factory, environ={}, page_reader=reader
    )
    assert result["result"] == "DISABLED"
    reader.assert_not_called()


@pytest.mark.integration
def test_scheduled_refresh_caches_up_to_100_real_rows(
    factory, clean_refreshes, nansen_wallets
):
    reader, calls = fake_pages(nansen_wallets, 130)
    result = trader_discovery.run_discovery_once(
        factory.kw["bind"], factory,
        trigger="SCHEDULED", environ=ENABLED_ENV, page_reader=reader,
    )
    assert result["result"] == "SUCCESS"
    assert result["records_saved"] == 100
    assert result["pages_requested"] == 3
    assert calls == [(1, 40), (2, 40), (3, 40)]
    with factory() as session:
        refresh = session.execute(
            select(TraderDiscoveryRefresh).where(
                TraderDiscoveryRefresh.source == trader_discovery.SOURCE
            )
        ).scalar_one()
        assert refresh.trigger == "SCHEDULED"
        assert refresh.status == "SUCCESS"
        assert refresh.pages_requested == 3
        assert refresh.credits_reserved == 15
        assert refresh.credits_used is None
        snapshots = session.execute(
            select(TraderMetricsSnapshot)
            .join(
                TraderCandidate,
                TraderCandidate.id == TraderMetricsSnapshot.trader_candidate_id,
            )
            .where(TraderCandidate.wallet_address.in_(nansen_wallets))
        ).scalars().all()
    assert len(snapshots) == 100
    # Missing metrics stay NULL; nothing is fabricated.
    assert all(s.account_value_usd is None for s in snapshots)
    assert all(s.drawdown is None for s in snapshots)
    assert {s.metrics_status for s in snapshots} == {"PARTIAL"}


@pytest.mark.integration
def test_pagination_stops_at_the_api_last_page(
    factory, clean_refreshes, nansen_wallets
):
    reader, calls = fake_pages(nansen_wallets, 25)
    result = trader_discovery.run_discovery_once(
        factory.kw["bind"], factory, environ=ENABLED_ENV, page_reader=reader
    )
    assert result["records_saved"] == 25
    assert calls == [(1, 40)]


@pytest.mark.integration
def test_refresh_interval_blocks_repeat_calls_until_due(
    factory, clean_refreshes, nansen_wallets
):
    start = datetime.now(UTC)
    reader, calls = fake_pages(nansen_wallets, 10)
    engine = factory.kw["bind"]
    first = trader_discovery.run_discovery_once(
        engine, factory, environ=ENABLED_ENV, page_reader=reader, now=start
    )
    assert first["result"] == "SUCCESS"
    # A page refresh or scheduler tick inside the interval: no Nansen call.
    for minutes in (1, 30, 59):
        skipped = trader_discovery.run_discovery_once(
            engine, factory, environ=ENABLED_ENV, page_reader=reader,
            now=start + timedelta(minutes=minutes),
        )
        assert skipped["result"] == "SKIPPED_COOLDOWN"
    assert len(calls) == 1
    due = trader_discovery.run_discovery_once(
        engine, factory, environ=ENABLED_ENV, page_reader=reader,
        now=start + timedelta(minutes=61),
    )
    assert due["result"] == "SUCCESS"
    assert len(calls) == 2


@pytest.mark.integration
def test_daily_credit_budget_is_enforced_from_durable_records(
    factory, clean_refreshes, nansen_wallets
):
    env = {**ENABLED_ENV, "NANSEN_DISCOVERY_MAX_DAILY_CREDITS": "20"}
    start = datetime.now(UTC)
    reader, calls = fake_pages(nansen_wallets, 130)
    engine = factory.kw["bind"]
    first = trader_discovery.run_discovery_once(
        engine, factory, environ=env, page_reader=reader, now=start
    )
    assert first["result"] == "SUCCESS"  # 3 pages x 5 = 15 credits
    second = trader_discovery.run_discovery_once(
        engine, factory, environ=env, page_reader=reader,
        now=start + timedelta(minutes=61),
    )
    assert second["result"] == "SKIPPED_BUDGET"
    assert second["credits_reserved_24h"] == 15
    assert len(calls) == 3

    tiny = {**ENABLED_ENV, "NANSEN_DISCOVERY_MAX_DAILY_CREDITS": "10"}
    never = Mock(side_effect=AssertionError("Nansen called"))
    over = trader_discovery.run_discovery_once(
        engine, factory, environ=tiny, page_reader=never,
        now=start + timedelta(days=2),
    )
    assert over["result"] == "SKIPPED_BUDGET"
    never.assert_not_called()


def test_refresh_interval_is_clamped_to_safe_bounds():
    assert trader_discovery.load_discovery_config({})["refresh_minutes"] == 60
    low = {"NANSEN_DISCOVERY_REFRESH_MINUTES": "1"}
    assert trader_discovery.load_discovery_config(low)["refresh_minutes"] == 30
    many = {"NANSEN_DISCOVERY_MAX_TRADERS": "5000"}
    assert trader_discovery.load_discovery_config(many)["max_traders"] == 100
    missing = trader_discovery.load_discovery_config({})
    assert missing["credits_per_call"] is None
    assert missing["enabled"] is False


def test_leaderboard_request_keeps_premium_labels_false(monkeypatch):
    sent = {}

    class Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self, _limit):
            return json.dumps(
                {"data": [], "pagination": {"is_last_page": True}}
            ).encode()

    def fake_urlopen(request, timeout):
        sent["body"] = json.loads(request.data)
        return Response()

    monkeypatch.setattr(trader_discovery, "urlopen", fake_urlopen)
    rows, last = trader_discovery.fetch_leaderboard_page("k", 2, 100)
    assert rows == [] and last is True
    assert sent["body"]["premium_labels"] is False
    assert sent["body"]["pagination"] == {"page": 2, "per_page": 100}


@pytest.mark.integration
def test_top_traders_page_reads_cache_without_calling_nansen(
    api, monkeypatch
):
    monkeypatch.setattr(
        trader_discovery,
        "urlopen",
        Mock(side_effect=AssertionError("Nansen called on page refresh")),
    )
    for _ in range(3):  # repeated Base44 page refreshes
        response = api.get(
            "/service/traders/top",
            headers={"Authorization": f"Bearer {TOKEN}"},
        )
        assert response.status_code == 200


@pytest.mark.integration
def test_scheduler_tick_uses_scheduled_trigger_and_never_raises(
    factory, monkeypatch
):
    seen = {}

    def fake_run(engine, session_factory, **kwargs):
        seen.update(kwargs)
        raise RuntimeError("boom")

    monkeypatch.setattr(trader_discovery_worker, "run_discovery_once", fake_run)
    result = trader_discovery_worker.run_scheduler_tick(
        factory.kw["bind"], factory
    )
    assert seen["trigger"] == "SCHEDULED"
    assert result == {"result": "TICK_FAILED", "error": "RuntimeError"}


# ---------------------------------------------------------------------------
# No trading execution
# ---------------------------------------------------------------------------


def test_new_modules_expose_no_trading_operations():
    from app.services import audit_journal, trader_follow

    forbidden = {
        "order", "orders", "sign", "withdraw", "transfer", "trade", "execute",
        "buy", "sell",
    }
    for module in (
        audit_journal, trader_follow, trader_discovery, trader_discovery_worker
    ):
        for name, member in inspect.getmembers(module, inspect.isfunction):
            if member.__module__ != module.__name__:
                continue
            assert not forbidden & set(name.lower().split("_")), name


# ---------------------------------------------------------------------------
# Migration 0019 preserves historical events
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_0019_preserves_history_and_fabricates_nothing(
    migrated_postgres, factory, candidates
):
    import os

    from alembic import command

    from tests.helpers import alembic_config

    wallet = candidates()
    config = alembic_config()
    os.environ["DATABASE_URL"] = migrated_postgres.database_url
    os.environ["DATABASE_SSL_MODE"] = migrated_postgres.database_ssl_mode
    get_settings.cache_clear()
    engine = factory.kw["bind"]
    insert = text("""
        INSERT INTO trader_position_events
            (id, trader_candidate_id, wallet_address, asset, event_type,
             current_side, current_size, source, observed_at,
             deduplication_key, raw_evidence)
        SELECT :id, c.id, c.wallet_address, 'BTC', :event_type, 'LONG', 1,
               'hyperliquid', now(), :key, CAST(:raw AS jsonb)
        FROM trader_candidates c WHERE c.wallet_address = :wallet
    """)
    live_id, fill_id = uuid4(), uuid4()
    try:
        command.downgrade(config, "0018_day1_final_compliance")
        with engine.begin() as connection:
            connection.execute(insert, {
                "id": live_id, "event_type": "OPEN", "key": uuid4().hex,
                "wallet": wallet,
                "raw": json.dumps({"previous": None, "current": {}}),
            })
            connection.execute(insert, {
                "id": fill_id, "event_type": "INCREASE", "key": uuid4().hex,
                "wallet": wallet,
                "raw": json.dumps({
                    "kind": "historical_fill",
                    "fill": {"tid": 91, "oid": 92, "px": "123.5"},
                }),
            })
    finally:
        command.upgrade(config, "head")
        get_settings.cache_clear()

    with engine.connect() as connection:
        rows = {
            row["id"]: row
            for row in connection.execute(text("""
                SELECT id, event_type, source_normalization_version,
                       processing_status, source_fill_id, source_order_id,
                       detected_price
                FROM trader_position_events WHERE wallet_address = :w
            """), {"w": wallet}).mappings()
        }
    live, fill = rows[live_id], rows[fill_id]
    # Original classification kept; no version invented for old rows.
    assert live["event_type"] == "OPEN"
    assert live["source_normalization_version"] is None
    assert live["processing_status"] == "APPLIED"
    assert live["source_fill_id"] is None
    assert live["detected_price"] is None
    # Identifiers copied only from the stored raw Hyperliquid fill.
    assert fill["processing_status"] == "RECOVERED"
    assert fill["source_fill_id"] == "91"
    assert fill["source_order_id"] == "92"
    assert fill["detected_price"] == Decimal("123.5")
