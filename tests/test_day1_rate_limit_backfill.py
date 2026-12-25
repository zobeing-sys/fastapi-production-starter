"""Hyperliquid weighted, durable rate-limit budget and bounded backfill
retry backoff.

PostgreSQL integration. Durable-limiter tests use unique synthetic provider
names; tests that go through the real Hyperliquid client use the real
provider name and clean its rows before and after. No request ever leaves
the process: urlopen is replaced in every test that reaches the client.

Synthetic evidence only. NO TRADING. NO SIGNING. NO ORDERS.
"""

from __future__ import annotations

import io
import json
import os
import pathlib
import subprocess
import sys
import threading
from datetime import UTC, datetime, timedelta
from urllib.error import HTTPError
from uuid import uuid4

import pytest
from sqlalchemy import delete, select, text

from app.db.session import create_engine_from_settings, create_session_factory
from app.models.trader_candidate import TraderCandidate
from app.models.trader_position_monitor_state import TraderPositionMonitorState
from app.models.trader_watchlist import TraderWatchlist
from app.services import hyperliquid_account_state as hl
from app.services.backfill_retry import (
    BackoffPolicy,
    backoff_seconds,
    load_backoff_policy,
    record_backfill_failure,
)
from app.services.critical_evidence import reconciliation_unavailable_incident_type
from app.services.hyperliquid_historical_fills import fetch_user_fills
from app.services.rate_limit_priority import (
    CURRENT_STATE_CONFIRMATION,
    HYPERLIQUID_INFO,
    RECONCILIATION,
    SOURCE_MONITORING,
    DurableRateLimiter,
    RateLimitDenied,
    configure_rate_limit_store,
    declared_hyperliquid_budget,
    hyperliquid_request_weight,
    persist_rate_limit_status,
    rate_limit_evidence,
    request_priority,
)
from app.workers import position_monitor_worker as worker
from tests.evidence_helpers import random_wallet
from tests.test_critical_evidence_producers import (
    CONSENT_AT,
    events,
    fill,
    seed_checkpoint,
    snapshot,
)

WALLET = "0x" + "12" * 20


# ---------------------------------------------------------------------------
# Fixtures and helpers
# ---------------------------------------------------------------------------


@pytest.fixture
def engine(migrated_postgres):
    engine = create_engine_from_settings(migrated_postgres)
    yield engine
    engine.dispose()


@pytest.fixture
def factory(engine):
    return create_session_factory(engine)


@pytest.fixture
def monitored(factory):
    """Committed ACTIVE + consented wallets; removed afterwards."""
    wallets: list[str] = []

    def add() -> tuple[str, str]:
        owner = f"backoff-worker-{uuid4().hex}"
        wallet = random_wallet()
        with factory.begin() as session:
            candidate = TraderCandidate(wallet_address=wallet,
                                        source="evidence_test",
                                        display_label="Backoff test")
            session.add(candidate)
            session.flush()
            session.add(TraderWatchlist(
                owner_id=owner, trader_candidate_id=candidate.id,
                wallet_address=wallet, status="ACTIVE", slot_number=1,
                monitoring_authorized=True, consent_granted_at=CONSENT_AT,
            ))
        wallets.append(wallet)
        return owner, wallet

    yield add
    if wallets:
        with factory.begin() as session:
            session.execute(text(
                "DELETE FROM wallet_source_evidence WHERE wallet_address = ANY(:w)"
            ), {"w": wallets})
            session.execute(delete(TraderCandidate).where(
                TraderCandidate.wallet_address.in_(wallets)))


@pytest.fixture
def provider(engine):
    name = f"test_provider_{uuid4().hex[:10]}"
    yield name
    with engine.begin() as connection:
        connection.execute(text(
            "DELETE FROM provider_rate_limit_ledger WHERE provider = :p"
        ), {"p": name})
        connection.execute(text(
            "DELETE FROM provider_rate_limit_status WHERE provider = :p"
        ), {"p": name})


@pytest.fixture
def hl_store(engine, monkeypatch):
    """Real Hyperliquid client wired to the durable budget (600 weight)."""

    def clean():
        with engine.begin() as connection:
            connection.execute(text(
                "DELETE FROM provider_rate_limit_ledger WHERE provider = :p"
            ), {"p": HYPERLIQUID_INFO})
            connection.execute(text(
                "DELETE FROM provider_rate_limit_status WHERE provider = :p"
            ), {"p": HYPERLIQUID_INFO})

    clean()
    monkeypatch.setenv("HYPERLIQUID_INFO_MAX_WEIGHT_PER_MINUTE", "600")
    monkeypatch.delenv("HYPERLIQUID_INFO_WEIGHT_PER_ITEM_BATCH", raising=False)
    configure_rate_limit_store(engine, producer="test-worker")
    yield engine
    configure_rate_limit_store(None, producer="tests")
    clean()


def limiter(engine, provider, budget=600, producer="worker-a"):
    return DurableRateLimiter(engine, provider, budget, producer=producer)


def ledger(engine, provider=HYPERLIQUID_INFO):
    with engine.connect() as connection:
        return [dict(r) for r in connection.execute(text("""
            SELECT priority, work_class, request_type, reserved_weight, weight,
                   settled, items, producer
            FROM provider_rate_limit_ledger WHERE provider = :p ORDER BY id
        """), {"p": provider}).mappings().all()]


def used(engine, provider):
    with engine.connect() as connection:
        return connection.execute(text("""
            SELECT COALESCE(sum(weight), 0) FROM provider_rate_limit_ledger
            WHERE provider = :p
              AND consumed_at > clock_timestamp() - interval '60 seconds'
        """), {"p": provider}).scalar_one()


class FakeResponse:
    def __init__(self, payload):
        self.status = 200
        self._body = json.dumps(payload).encode()

    def read(self, _limit):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False


def fake_urlopen(payload_for, calls):
    def opener(request, timeout):
        body = json.loads(request.data)
        calls.append(body)
        return FakeResponse(payload_for(body))

    return opener


def fills_payload(n):
    base = 1_700_000_000_000
    return [{"coin": "BTC", "side": "B", "sz": "1", "px": "100",
             "time": base + i, "tid": i, "oid": i, "hash": f"0x{i:064x}",
             "dir": "Open Long", "startPosition": "0", "crossed": True,
             "fee": "0", "feeToken": "USDC", "closedPn": "0"}
            for i in range(n)]


# ---------------------------------------------------------------------------
# Documented weights
# ---------------------------------------------------------------------------


def test_documented_info_weights():
    def w(name):
        return hyperliquid_request_weight({"type": name}).reserve_weight

    assert w("clearinghouseState") == 2
    assert hyperliquid_request_weight({"type": "allMids"}).reserve_weight == 2
    assert hyperliquid_request_weight({"type": "userRole"}).reserve_weight == 60
    # "All other documented info requests have weight 20."
    assert hyperliquid_request_weight({"type": "meta"}).reserve_weight == 20
    fills = hyperliquid_request_weight({"type": "userFillsByTime"})
    assert fills.base_weight == 20
    assert fills.items_per_batch == 20
    assert fills.reserve_weight == 20 + 2000 // 20  # worst case reserved first
    with pytest.raises(ValueError):
        hyperliquid_request_weight({"type": "recentTrades"})  # no bound
    candles = hyperliquid_request_weight({"type": "candleSnapshot"})
    assert candles.reserve_weight == 20 + -(-5000 // 60)
    with pytest.raises(ValueError):
        hyperliquid_request_weight({})


@pytest.mark.parametrize("items, expected", [
    (0, 20), (1, 21), (20, 21), (21, 22), (40, 22), (41, 23), (2000, 120),
])
def test_response_size_dependent_weight_rounds_up(items, expected):
    weight = hyperliquid_request_weight({"type": "userFillsByTime"})
    assert weight.settled_weight(items) == expected
    assert weight.settled_weight(None) == weight.reserve_weight


def test_item_batch_weight_is_configurable_and_bounded():
    env = {"HYPERLIQUID_INFO_WEIGHT_PER_ITEM_BATCH": "2"}
    doubled = hyperliquid_request_weight({"type": "userFillsByTime"}, env)
    assert doubled.settled_weight(41) == 20 + 2 * 3
    junk = hyperliquid_request_weight({"type": "userFillsByTime"},
                                      {"HYPERLIQUID_INFO_WEIGHT_PER_ITEM_BATCH": "99"})
    assert junk.batch_weight == 1


def test_budget_never_above_documented_limit():
    assert declared_hyperliquid_budget({}) is None
    assert declared_hyperliquid_budget(
        {"HYPERLIQUID_INFO_MAX_WEIGHT_PER_MINUTE": "600"}) == 600
    assert declared_hyperliquid_budget(
        {"HYPERLIQUID_INFO_MAX_WEIGHT_PER_MINUTE": "1200"}) == 1200
    for bad in ("1201", "0", "-5", "lots"):
        assert declared_hyperliquid_budget(
            {"HYPERLIQUID_INFO_MAX_WEIGHT_PER_MINUTE": bad}) is None


@pytest.mark.integration
def test_weighted_info_requests_through_real_client(hl_store, monkeypatch):
    calls = []

    def payload_for(body):
        if body["type"] == "clearinghouseState":
            return {"assetPositions": [], "time": 1_700_000_000_000}
        return fills_payload(45)

    monkeypatch.setattr(hl, "urlopen", fake_urlopen(payload_for, calls))
    with request_priority(SOURCE_MONITORING):
        hl.post_info_request({"type": "clearinghouseState", "user": WALLET})
    with request_priority(RECONCILIATION):
        rows = fetch_user_fills(WALLET, 0, 10)
    assert len(rows) == 45
    entries = ledger(hl_store)
    assert [(e["request_type"], e["priority"], e["reserved_weight"], e["weight"],
             e["items"], e["settled"]) for e in entries] == [
        ("clearinghouseState", 1, 2, 2, None, True),
        ("userFillsByTime", 0, 120, 23, 45, True),  # 20 + ceil(45/20)
    ]
    assert used(hl_store, HYPERLIQUID_INFO) == 25
    assert all(e["producer"] == "test-worker" for e in entries)


@pytest.mark.integration
def test_failed_response_keeps_worst_case_charge(hl_store, monkeypatch):
    def broken(_request, timeout):
        raise OSError("connection reset")

    monkeypatch.setattr(hl, "urlopen", broken)
    with request_priority(RECONCILIATION):
        with pytest.raises(RuntimeError, match="unavailable"):
            fetch_user_fills(WALLET, 0, 10)
    assert ledger(hl_store)[0]["weight"] == 120


# ---------------------------------------------------------------------------
# Fail closed
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_fail_closed_without_store_budget_or_database(engine, provider, monkeypatch):
    def forbidden(*_a, **_k):
        raise AssertionError("no request may leave without admission")

    monkeypatch.setattr(hl, "urlopen", forbidden)
    monkeypatch.setenv("HYPERLIQUID_INFO_MAX_WEIGHT_PER_MINUTE", "600")
    configure_rate_limit_store(None, producer="tests")
    with pytest.raises(RateLimitDenied, match="budget_store_unavailable"):
        hl.post_info_request({"type": "clearinghouseState", "user": WALLET})

    assert limiter(engine, provider, budget=None).try_acquire(
        RECONCILIATION, 2).reason == "limit_unknown_fail_closed"

    dead = create_engine_from_settings(
        __import__("tests.helpers", fromlist=["make_settings"]).make_settings(
            database_url="postgresql://invalid:invalid@127.0.0.1:1/unreachable"))
    try:
        decision = limiter(dead, provider).try_acquire(RECONCILIATION, 2)
        assert decision.allowed is False
        assert decision.reason == "budget_unavailable_fail_closed"
    finally:
        dead.dispose()

    configure_rate_limit_store(engine, producer="tests")
    monkeypatch.delenv("HYPERLIQUID_INFO_MAX_WEIGHT_PER_MINUTE")
    with pytest.raises(RateLimitDenied, match="limit_unknown"):
        hl.post_info_request({"type": "clearinghouseState", "user": WALLET})
    with pytest.raises(RateLimitDenied, match="unknown_weight"):
        hl.post_info_request({"type": "recentTrades"})


# ---------------------------------------------------------------------------
# Priority, exhaustion, sharing and concurrency
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_priority_ceilings_in_weight_units(engine, provider):
    lim = limiter(engine, provider)
    # P3 150, P2 300, P1 450, P0 600 of a 600-weight window.
    assert sum(lim.try_acquire("NANSEN_DISCOVERY", 50).allowed for _ in range(10)) == 3
    assert sum(lim.try_acquire("ASSET_RISK_REFRESH", 50).allowed
               for _ in range(10)) == 3
    assert sum(lim.try_acquire(SOURCE_MONITORING, 50).allowed for _ in range(10)) == 3
    assert sum(lim.try_acquire(RECONCILIATION, 50).allowed for _ in range(10)) == 3
    assert used(engine, provider) == 600
    # Exhausted: even P0 is denied, the denial is durable and pauses P2/P3.
    denied = lim.try_acquire(CURRENT_STATE_CONFIRMATION, 2)
    assert denied.reason == "priority_ceiling_reached"
    other = limiter(engine, provider, producer="worker-b")
    assert other.try_acquire("MARKET_DATA", 1).reason == "paused_for_recovery"
    with engine.begin() as connection:
        persist_rate_limit_status_for(connection, provider)
        assert rate_limit_evidence(connection, provider)["status"] == "P0_STARVED"


def persist_rate_limit_status_for(connection, provider):
    connection.execute(text(
        "UPDATE provider_rate_limit_status SET updated_at = clock_timestamp() "
        "WHERE provider = :p"), {"p": provider})


@pytest.mark.integration
def test_recovery_flag_shared_and_p0_never_paused(engine, provider):
    a = limiter(engine, provider, producer="worker-a")
    b = limiter(engine, provider, producer="worker-b")
    a.set_recovery_active(True)
    assert b.try_acquire("NANSEN_DISCOVERY", 1).reason == "paused_for_recovery"
    assert b.try_acquire("ASSET_RISK_REFRESH", 1).reason == "paused_for_recovery"
    assert b.try_acquire(SOURCE_MONITORING, 2).allowed
    assert b.try_acquire(RECONCILIATION, 120).allowed
    a.set_recovery_active(False)
    assert b.try_acquire("ASSET_RISK_REFRESH", 1).allowed


@pytest.mark.integration
def test_concurrent_requests_never_overspend(migrated_postgres, provider):
    engines = [create_engine_from_settings(migrated_postgres) for _ in range(4)]
    results: list[bool] = []
    lock = threading.Lock()

    def worker_thread(index):
        lim = limiter(engines[index % 4], provider, producer=f"worker-{index}")
        decision = lim.try_acquire(RECONCILIATION, 50)
        with lock:
            results.append(decision.allowed)

    threads = [threading.Thread(target=worker_thread, args=(i,)) for i in range(24)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    try:
        assert len(results) == 24
        assert sum(results) == 12  # 12 x 50 = 600, never more
        assert used(engines[0], provider) == 600
    finally:
        for e in engines:
            e.dispose()


@pytest.mark.integration
def test_budget_shared_across_worker_processes(engine, provider, migrated_postgres):
    """A second OS process sees and respects the same durable budget."""
    lim = limiter(engine, provider)
    assert lim.try_acquire(SOURCE_MONITORING, 100).allowed
    script = (
        "import sys, json\n"
        "from app.db.session import create_engine_from_settings\n"
        "from app.services.rate_limit_priority import DurableRateLimiter\n"
        "from tests.helpers import make_settings\n"
        "engine = create_engine_from_settings(make_settings("
        "database_url=sys.argv[1], database_ssl_mode='prefer'))\n"
        "lim = DurableRateLimiter(engine, sys.argv[2], 600, producer='proc-b')\n"
        "print(json.dumps([lim.try_acquire('SOURCE_MONITORING', 400).allowed,"
        " lim.try_acquire('SOURCE_MONITORING', 300).allowed]))\n"
        "engine.dispose()\n"
    )
    root = pathlib.Path(__file__).resolve().parents[1]
    completed = subprocess.run(
        [sys.executable, "-c", script, migrated_postgres.database_url, provider],
        cwd=root, env={**os.environ}, capture_output=True, text=True, timeout=60,
    )
    assert completed.returncode == 0, completed.stderr
    # 100 + 400 > 450 (P1 ceiling) is refused; 100 + 300 fits.
    assert json.loads(completed.stdout.strip().splitlines()[-1]) == [False, True]
    assert used(engine, provider) == 400
    assert lim.try_acquire(SOURCE_MONITORING, 100).allowed is False  # 500 > 450
    assert lim.try_acquire(RECONCILIATION, 200).allowed is True      # P0 to 600
    producers = {r["producer"] for r in ledger(engine, provider)}
    assert producers == {"worker-a", "proc-b"}


# ---------------------------------------------------------------------------
# Provider 429 and Retry-After
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_provider_429_retry_after_pauses_every_worker(hl_store, monkeypatch):
    def throttled(request, timeout):
        raise HTTPError(hl.INFO_URL, 429, "Too Many Requests",
                        {"Retry-After": "30"}, io.BytesIO(b""))

    monkeypatch.setattr(hl, "urlopen", throttled)
    with request_priority(SOURCE_MONITORING):
        with pytest.raises(hl.HyperliquidHTTPError) as exc:
            hl.post_info_request({"type": "clearinghouseState", "user": WALLET})
    assert str(exc.value) == "Hyperliquid HTTP 429"
    assert exc.value.retry_after_seconds == 30
    other = limiter(hl_store, HYPERLIQUID_INFO, producer="another-worker")
    decision = other.try_acquire(CURRENT_STATE_CONFIRMATION, 2)
    assert decision.reason == "provider_throttled"
    assert 25 <= decision.retry_after_seconds <= 30
    with request_priority(RECONCILIATION):
        with pytest.raises(RateLimitDenied) as denied:
            hl.post_info_request({"type": "clearinghouseState", "user": WALLET})
    assert denied.value.retry_after_seconds is not None
    with hl_store.begin() as connection:
        persist_rate_limit_status(connection, producer="test")
        assert rate_limit_evidence(connection)["status"] == "THROTTLED"


@pytest.mark.integration
def test_429_without_retry_after_waits_one_window(engine, provider):
    lim = limiter(engine, provider)
    lim.note_throttle(None)
    decision = lim.try_acquire(RECONCILIATION, 2)
    assert decision.reason == "provider_throttled"
    assert 55 <= decision.retry_after_seconds <= 60


# ---------------------------------------------------------------------------
# Exponential backoff
# ---------------------------------------------------------------------------


def test_exponential_backoff_bounded_with_jitter():
    policy = BackoffPolicy(base_seconds=30, max_seconds=900)
    low = [backoff_seconds(n, policy=policy, rng=lambda: 0.0) for n in range(1, 9)]
    high = [backoff_seconds(n, policy=policy, rng=lambda: 1.0) for n in range(1, 9)]
    assert high == [30, 60, 120, 240, 480, 900, 900, 900]
    assert low == [15, 30, 60, 120, 240, 450, 450, 450]
    assert min(low) >= policy.base_seconds / 2  # never every cycle (10 s)
    # Provider Retry-After wins when longer, and is itself bounded.
    assert backoff_seconds(1, retry_after_seconds=120, policy=policy,
                           rng=lambda: 1.0) == 120
    assert backoff_seconds(1, retry_after_seconds=10**9, policy=policy) == 3600
    assert load_backoff_policy({"FOMOCOPY_BACKFILL_RETRY_BASE_SECONDS": "5000",
                                "FOMOCOPY_BACKFILL_RETRY_MAX_SECONDS": "60"}) == (
        BackoffPolicy()
    )


@pytest.mark.integration
def test_backoff_state_persists_and_grows(engine):
    wallet = "0x" + uuid4().hex + uuid4().hex[:8]
    now = datetime.now(UTC)
    try:
        with engine.begin() as connection:
            first = record_backfill_failure(connection, wallet, error="e1",
                                            now=now, rng=lambda: 1.0)
            second = record_backfill_failure(connection, wallet, error="e2",
                                             now=now, rng=lambda: 1.0)
            row = connection.execute(text(
                "SELECT backfill_failures, backfill_last_error FROM "
                "wallet_source_evidence WHERE wallet_address = :w"),
                {"w": wallet}).one()
        assert (first - now).total_seconds() == 30
        assert (second - now).total_seconds() == 60
        assert tuple(row) == (2, "e2")
    finally:
        with engine.begin() as connection:
            connection.execute(text(
                "DELETE FROM wallet_source_evidence WHERE wallet_address = :w"),
                {"w": wallet})


# ---------------------------------------------------------------------------
# Worker backfill: backoff, restart, recovery, no duplicates, consent
# ---------------------------------------------------------------------------


class CountingReader:
    def __init__(self):
        self.calls = 0
        self.error: Exception | None = None
        self.fills: list = []

    def __call__(self, _wallet, start_ms, end_ms):
        assert start_ms < end_ms
        self.calls += 1
        if self.error is not None:
            raise self.error
        return list(self.fills)


def observe(factory, owner, wallet, monkeypatch, snap, reader):
    monkeypatch.setattr(worker, "fetch_account_snapshot", lambda _w: snap)
    return worker.observe_one(factory, owner, wallet, fills_reader=reader)


def retry_row(engine, wallet):
    with engine.connect() as connection:
        return connection.execute(text("""
            SELECT backfill_failures, backfill_next_attempt_at,
                   backfill_last_error, reconciliation_status
            FROM wallet_source_evidence WHERE wallet_address = :w
        """), {"w": wallet}).mappings().one()


def checkpoint_of(factory, wallet):
    with factory() as session:
        return session.execute(
            select(TraderPositionMonitorState.last_snapshot_at)
            .where(TraderPositionMonitorState.wallet_address == wallet)
        ).scalar_one()


@pytest.fixture
def gap_wallet(engine, factory, monitored):
    owner, wallet = monitored()
    checkpoint = datetime.now(UTC) - timedelta(minutes=10)
    seed_checkpoint(factory, wallet, [("BTC", "LONG", "1", "100")], checkpoint)
    yield owner, wallet, checkpoint
    with engine.begin() as connection:
        connection.execute(text(
            "DELETE FROM service_incidents WHERE incident_key = :k"),
            {"k": "hyperliquid_info:"
                  + reconciliation_unavailable_incident_type(wallet)})


@pytest.mark.integration
def test_backfill_backoff_restart_recovery_and_no_duplicates(
    engine, factory, gap_wallet, monkeypatch
):
    owner, wallet, checkpoint = gap_wallet
    current = snapshot(wallet, [("BTC", "LONG", "3", "100"),
                                ("SOL", "LONG", "5", "20")])
    reader = CountingReader()
    reader.error = hl.HyperliquidHTTPError(429, retry_after_seconds=120)

    failed = observe(factory, owner, wallet, monkeypatch, current, reader)
    assert failed["observation_status"] == "RECONCILIATION_UNAVAILABLE"
    assert reader.calls == 1
    row = retry_row(engine, wallet)
    assert row["backfill_failures"] == 1
    assert row["reconciliation_status"] == "UNAVAILABLE"  # never VERIFIED
    wait = (row["backfill_next_attempt_at"] - datetime.now(UTC)).total_seconds()
    assert 110 <= wait <= 121  # Retry-After (120 s) beats the 15-30 s backoff
    assert events(factory, wallet) == []
    assert checkpoint_of(factory, wallet) == checkpoint

    # Several worker cycles during backoff: no fills request at all.
    for _ in range(3):
        cycle = observe(factory, owner, wallet, monkeypatch, current, reader)
        assert cycle["backfill_backing_off"] is True
        assert cycle["reconciliation_status"] == "UNAVAILABLE"
    assert reader.calls == 1
    assert retry_row(engine, wallet)["backfill_failures"] == 1

    # Worker restart during backoff: a fresh process (new engine and
    # session factory, empty in-process state) reads the persisted backoff.
    restarted_engine = create_engine_from_settings(
        __import__("app.core.config", fromlist=["get_settings"]).get_settings())
    try:
        restarted = create_session_factory(restarted_engine)
        cycle = observe(restarted, owner, wallet, monkeypatch, current, reader)
        assert cycle["backfill_backing_off"] is True
        assert reader.calls == 1

        # Backoff elapsed: the retry is state-convergent.
        with restarted_engine.begin() as connection:
            connection.execute(text(
                "UPDATE wallet_source_evidence SET backfill_next_attempt_at = "
                "now() - interval '1 second' WHERE wallet_address = :w"),
                {"w": wallet})
        reader.error = None
        reader.fills = [
            fill("a", "BTC", "B", "2", "100", checkpoint + timedelta(minutes=1)),
            fill("b", "SOL", "B", "5", "20", checkpoint + timedelta(minutes=2)),
        ]
        recovered = observe(restarted, owner, wallet, monkeypatch, current, reader)
    finally:
        restarted_engine.dispose()
    assert recovered["observation_status"] == "RECONCILED_BACKFILL"
    assert reader.calls == 2
    row = retry_row(engine, wallet)
    assert row["reconciliation_status"] == "VERIFIED"
    assert row["backfill_failures"] == 0
    assert row["backfill_next_attempt_at"] is None
    recovered_events = events(factory, wallet)
    assert len(recovered_events) == 2
    # Recovered OPEN / INCREASE are historical, never actionable.
    for event in recovered_events:
        assert event.raw_evidence.get("replay_policy") == "HISTORICAL_NOT_ACTIONABLE"

    # The same state again: no duplicate events.
    again = observe(factory, owner, wallet, monkeypatch, current, reader)
    assert again["observation_status"] != "RECONCILIATION_UNAVAILABLE"
    assert len(events(factory, wallet)) == 2


@pytest.mark.integration
def test_rate_limit_denied_backfill_backs_off(engine, factory, gap_wallet,
                                              monkeypatch):
    owner, wallet, _ = gap_wallet
    current = snapshot(wallet, [("BTC", "LONG", "2", "100")])
    reader = CountingReader()
    reader.error = RateLimitDenied(HYPERLIQUID_INFO, RECONCILIATION,
                                   "provider_throttled", retry_after_seconds=200)
    result = observe(factory, owner, wallet, monkeypatch, current, reader)
    assert result["observation_status"] == "RECONCILIATION_UNAVAILABLE"
    row = retry_row(engine, wallet)
    wait = (row["backfill_next_attempt_at"] - datetime.now(UTC)).total_seconds()
    assert 190 <= wait <= 201
    assert row["backfill_last_error"].startswith("RateLimitDenied")


@pytest.mark.integration
def test_revoked_wallet_during_backoff_is_not_fetched(engine, factory, gap_wallet,
                                                      monkeypatch):
    owner, wallet, _ = gap_wallet
    current = snapshot(wallet, [("BTC", "LONG", "2", "100")])
    reader = CountingReader()
    reader.error = RuntimeError("fills down")
    observe(factory, owner, wallet, monkeypatch, current, reader)
    with engine.begin() as connection:
        connection.execute(text("""
            UPDATE trader_watchlist SET status = 'RELEASING',
                monitoring_authorized = false, consent_revoked_at = now()
            WHERE wallet_address = :w
        """), {"w": wallet})
        connection.execute(text(
            "UPDATE wallet_source_evidence SET backfill_next_attempt_at = "
            "now() - interval '1 second' WHERE wallet_address = :w"), {"w": wallet})
    fetched = []
    monkeypatch.setattr(worker, "fetch_account_snapshot",
                        lambda w: fetched.append(w) or current)
    result = worker.observe_one(factory, owner, wallet, fills_reader=reader)
    assert result["observation_status"] == "SKIPPED_NOT_AUTHORIZED"
    assert fetched == [] and reader.calls == 1
    assert retry_row(engine, wallet)["backfill_failures"] == 1


def test_no_trading_request_types_in_weight_table():
    from app.services import rate_limit_priority as rl

    known = rl.HYPERLIQUID_WEIGHT_2 | rl.HYPERLIQUID_WEIGHT_60 | set(
        rl.HYPERLIQUID_ITEM_WEIGHTED)
    # Only read-only /info request types; no exchange actions.
    actions = {"order", "cancel", "cancelByCloid", "modify", "batchModify",
               "updateLeverage", "updateIsolatedMargin", "usdSend", "withdraw3"}
    assert not known & actions
    assert "api.hyperliquid.xyz/exchange" not in pathlib.Path(
        hl.__file__).read_text()
    assert hl.INFO_URL.endswith("/info")
