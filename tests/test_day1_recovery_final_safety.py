"""Day-1 recovery final safety.

1. Database failure exit: the position worker ends non-zero when it loses
   PostgreSQL (or its advisory lock) and exits 0 only after an intentional
   shutdown, so a platform restart policy restarts it after a failure.
2. Recovery state consistency: every checkpoint gap that forces the worker
   to recover (fill backfill) is persisted and opens a signal outage
   (RECONCILING -> RECOVERED -> LIVE), however short the gap was; the
   evaluator gap is aligned with the worker's catch-up threshold.

Process-level tests start the real worker (``run()``) in a subprocess
against the isolated test database through a local TCP proxy that can cut
database traffic, and against a local fixture Hyperliquid /info server.
Nothing leaves 127.0.0.1. Synthetic owners and wallets only.
NO TRADING. NO SIGNING. NO ORDERS.
"""

from __future__ import annotations

import json
import os
import pathlib
import signal as signal_module
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import uuid4

import pytest
from sqlalchemy import delete, text
from sqlalchemy.engine import make_url

from app.db.session import create_engine_from_settings, create_session_factory
from app.models.trader_candidate import TraderCandidate
from app.models.trader_watchlist import TraderWatchlist
from app.services.backfill_retry import record_recovery_gap
from app.services.critical_evidence import EvidenceThresholds, load_thresholds
from app.services.service_incidents import global_health_evidence
from app.services.signal_state import (
    BACKFILLING as SIG_BACKFILLING,
)
from app.services.signal_state import (
    LIVE,
    MARKET_DATA_FEED,
    RECONCILING,
    RECOVERED,
    SOURCE_USER_FEED,
    SignalObservation,
    SignalRecord,
    _gap_seconds,
    market_observation,
    next_signal_state,
)
from app.workers import position_monitor_worker as worker
from tests.evidence_helpers import LOCK_KEY, neutralize_shared_state, random_wallet
from tests.test_critical_evidence_producers import (
    CONSENT_AT,
    events,
    fill,
    seed_checkpoint,
    snapshot,
)
from tests.test_day1_reliability_compliance import (
    T,
    TcpProxy,
    evaluate,
    seed_ready,
    set_market,
    signal,
    transitions,
)

REPO = pathlib.Path(__file__).resolve().parents[1]
GAP_REASON = "recovery_gap_detected"


# ---------------------------------------------------------------------------
# Fixtures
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
def tx(engine):
    connection = engine.connect()
    transaction = connection.begin()
    try:
        neutralize_shared_state(connection)
        connection.execute(text(
            "DELETE FROM service_incidents WHERE incident_type LIKE 'SIGNAL_LOSS_%'"
        ))
        connection.execute(text("DELETE FROM signal_state_transitions"))
        yield connection
    finally:
        transaction.rollback()
        connection.close()


@pytest.fixture
def lock_pid(engine):
    holder = engine.connect()
    try:
        pid = holder.execute(text("SELECT pg_backend_pid()")).scalar_one()
        acquired = holder.execute(
            text("SELECT pg_try_advisory_lock(:key)"), {"key": LOCK_KEY}
        ).scalar_one()
        holder.commit()
        if not acquired:
            pytest.skip("authoritative lock held by another process")
        yield pid
    finally:
        holder.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": LOCK_KEY})
        holder.commit()
        holder.close()


@pytest.fixture
def monitored(factory):
    """Committed ACTIVE + consented synthetic wallets; removed afterwards."""
    wallets: list[str] = []

    def add() -> tuple[str, str]:
        owner = f"recovery-final-{uuid4().hex}"
        wallet = random_wallet()
        with factory.begin() as session:
            candidate = TraderCandidate(wallet_address=wallet,
                                        source="evidence_test",
                                        display_label="Recovery final test")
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
            session.execute(text(
                "DELETE FROM signal_states WHERE subject_key = ANY(:w)"
            ), {"w": wallets})
            session.execute(delete(TraderCandidate).where(
                TraderCandidate.wallet_address.in_(wallets)))


class FixtureHyperliquid:
    """Local /info server: clearinghouseState and userFillsByTime only."""

    def __init__(self):
        self.positions: dict[str, list] = {}
        self.fills: dict[str, list] = {}
        self.requests: list[dict] = []
        state = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def _send(self, code, payload):
                body = json.dumps(payload).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):  # noqa: N802
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                body = json.loads(raw or b"{}")
                kind = body.get("type")
                user = (body.get("user") or "").lower()
                state.requests.append({"path": self.path, "type": kind})
                if self.path != "/info":
                    return self._send(404, {})
                if kind == "clearinghouseState":
                    return self._send(200, {
                        "assetPositions": [
                            {"type": "oneWay",
                             "position": {"coin": c, "szi": s, "entryPx": p}}
                            for c, s, p in state.positions.get(user, [])
                        ],
                        "time": int(time.time() * 1000),
                    })
                if kind == "userFillsByTime":
                    start = body.get("startTime") or 0
                    end = body.get("endTime") or 10**15
                    return self._send(200, [
                        f for f in state.fills.get(user, [])
                        if start <= f["time"] <= end
                    ])
                return self._send(400, {})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/info"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


WORKER_SCRIPT = """
import os, sys
from app.services import hyperliquid_account_state as hl
hl.INFO_URL = os.environ["FIXTURE_INFO_URL"]
assert hl.INFO_URL.startswith("http://127.0.0.1:")
from app.workers import position_monitor_worker as w
w.POLL_SECONDS = 1
w.HEARTBEAT_SECONDS = 0.5
sys.exit(w.run())
"""


@pytest.fixture
def process_env(engine, migrated_postgres, lock_pid_free):
    """A TCP proxy to the test database, a fixture Hyperliquid server and a
    launcher for real worker processes. Cleans every committed row the
    worker processes write."""
    url = make_url(migrated_postgres.database_url)
    proxy = TcpProxy(url.host or "127.0.0.1", url.port or 5432)
    proxy.start()
    proxied = url.set(host="127.0.0.1", port=proxy.port)
    hl = FixtureHyperliquid()
    started_at = datetime.now(UTC)
    processes: list[subprocess.Popen] = []

    def launch(*, gap_seconds: int = 60) -> subprocess.Popen:
        env = dict(os.environ)
        env.update({
            "DATABASE_URL": proxied.render_as_string(hide_password=False),
            "FIXTURE_INFO_URL": hl.url,
            "HYPERLIQUID_INFO_MAX_WEIGHT_PER_MINUTE": "600",
            "FOMOCOPY_RECONCILIATION_GAP_SECONDS": str(gap_seconds),
            "PYTHONPATH": str(REPO),
        })
        process = subprocess.Popen(
            [sys.executable, "-c", WORKER_SCRIPT], cwd=REPO, env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
        processes.append(process)
        return process

    yield proxy, hl, launch
    for process in processes:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=10)
    proxy.stop()
    hl.close()
    with engine.begin() as connection:
        connection.execute(text(
            "DELETE FROM worker_registry WHERE id = :id"), {"id": worker.WORKER_ID})
        connection.execute(text("DELETE FROM signal_states"))
        connection.execute(text(
            "DELETE FROM signal_state_transitions WHERE occurred_at >= :t"),
            {"t": started_at})
        connection.execute(text(
            "DELETE FROM service_incidents WHERE first_detected_at >= :t"),
            {"t": started_at})
        for table in ("provider_rate_limit_ledger", "provider_rate_limit_status"):
            connection.execute(text(
                f"DELETE FROM {table} WHERE provider = 'hyperliquid_info'"))
        connection.execute(text(
            "DELETE FROM critical_evidence_checks WHERE updated_at >= :t"),
            {"t": started_at})


@pytest.fixture
def lock_pid_free(engine):
    with engine.connect() as connection:
        held = connection.execute(text(
            "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' "
            "AND objid = :key"), {"key": LOCK_KEY}).scalar_one()
    if held:
        pytest.skip("authoritative lock held by another process")


def wait_for(predicate, timeout=20.0, interval=0.2):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(interval)
    return predicate()


def registry(engine):
    with engine.connect() as connection:
        return connection.execute(text(
            "SELECT state, metadata FROM worker_registry WHERE id = :id"
        ), {"id": worker.WORKER_ID}).mappings().one_or_none()


def lock_held(engine) -> bool:
    with engine.connect() as connection:
        return bool(connection.execute(text(
            "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' "
            "AND objid = :key AND granted"), {"key": LOCK_KEY}).scalar_one())


def worker_running(engine) -> bool:
    row = registry(engine)
    return bool(row and row["state"] == "ACTIVE" and lock_held(engine))


def wallet_row(engine, wallet):
    with engine.connect() as connection:
        return connection.execute(text("""
            SELECT reconciliation_status, reconciliation_method,
                   reconciliation_checked_at, recovery_gap_started_at,
                   recovery_gap_detected_at, last_success_at
            FROM wallet_source_evidence WHERE wallet_address = :w
        """), {"w": wallet}).mappings().one_or_none()


def signal_history(engine, wallet):
    with engine.connect() as connection:
        return [tuple(r) for r in connection.execute(text("""
            SELECT from_state, to_state, reason FROM signal_state_transitions
            WHERE feed_class = 'SOURCE_USER_FEED' AND subject_key = :w
            ORDER BY id
        """), {"w": wallet}).all()]


def stored_signal(engine, wallet):
    with engine.connect() as connection:
        return connection.execute(text("""
            SELECT state, reason, outage_started_at, recovery_started_at
            FROM signal_states
            WHERE feed_class = 'SOURCE_USER_FEED' AND subject_key = :w
        """), {"w": wallet}).mappings().one_or_none()


def event_count(engine, wallet):
    with engine.connect() as connection:
        return connection.execute(text(
            "SELECT count(*), count(DISTINCT deduplication_key) "
            "FROM trader_position_events WHERE wallet_address = :w"
        ), {"w": wallet}).one()


def finish(process, timeout=20.0):
    try:
        output, _ = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        output, _ = process.communicate()
        pytest.fail(f"worker did not exit:\n{output[-3000:]}")
    return process.returncode, output


# ---------------------------------------------------------------------------
# Task 1 - database failure exit (process level)
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_database_outage_exits_non_zero(engine, process_env):
    proxy, hl, launch = process_env
    process = launch()
    assert wait_for(lambda: worker_running(engine)), "worker never started"

    proxy.stop()  # unexpected database failure
    code, output = finish(process)
    proxy.start()

    assert code == worker.EXIT_FAILURE != 0, output[-3000:]
    assert "Position worker heartbeat failed" in output
    assert "state=FAILED exit_code=1" in output
    # Advisory-lock safety: the dead session's lock is gone, a new worker
    # can take over.
    assert wait_for(lambda: not lock_held(engine), timeout=10)
    assert {r["path"] for r in hl.requests} <= {"/info"}


@pytest.mark.integration
def test_intentional_sigterm_exits_cleanly(engine, process_env):
    _proxy, hl, launch = process_env
    process = launch()
    assert wait_for(lambda: worker_running(engine)), "worker never started"

    process.send_signal(signal_module.SIGTERM)
    code, output = finish(process)

    assert code == worker.EXIT_OK == 0, output[-3000:]
    assert "state=STOPPED exit_code=0" in output
    assert registry(engine)["state"] == "STOPPED"
    assert not lock_held(engine)
    assert {r["path"] for r in hl.requests} <= {"/info"}


@pytest.mark.integration
def test_restart_after_outage_reloads_state_and_records_recovery(
    engine, monitored, process_env
):
    """Worker killed by a short database outage (well under 120 s); the
    restarted worker re-acquires the lock, reloads the durable checkpoint,
    backfills, records the outage and never duplicates an observation."""
    proxy, hl, launch = process_env
    _owner, wallet = monitored()
    hl.positions[wallet] = [["BTC", "1", "100"]]
    first = launch(gap_seconds=2)
    assert wait_for(lambda: (wallet_row(engine, wallet) or {}).get(
        "reconciliation_status") == "VERIFIED"), "baseline never observed"
    assert wait_for(lambda: (stored_signal(engine, wallet) or {}).get(
        "state") == LIVE), "signal never LIVE"

    # Short outage: the database disappears, the worker exits non-zero.
    proxy.stop()
    outage_at = datetime.now(UTC)
    code, output = finish(first)
    assert code == worker.EXIT_FAILURE, output[-3000:]
    # The trader moved while nobody was watching.
    now_ms = int(time.time() * 1000)
    hl.positions[wallet] = [["BTC", "3", "100"]]
    hl.fills[wallet] = [{"tid": 777001, "coin": "BTC", "side": "B", "sz": "2",
                         "px": "100", "time": now_ms, "hash": "0xfixture1"}]
    time.sleep(3)  # longer than the 2 s catch-up threshold
    proxy.start()

    second = launch(gap_seconds=2)
    try:
        recovered = wait_for(lambda: event_count(engine, wallet)[0] >= 1)
        assert recovered, "restarted worker never backfilled"
        row = wallet_row(engine, wallet)
        assert row["recovery_gap_started_at"] is not None
        assert row["recovery_gap_started_at"] <= outage_at
        assert row["recovery_gap_detected_at"] > outage_at
        assert wait_for(lambda: (stored_signal(engine, wallet) or {}).get(
            "state") == LIVE, timeout=20), signal_history(engine, wallet)
        time.sleep(2.5)  # more cycles: no duplicate observation
        assert event_count(engine, wallet) == (1, 1)
    finally:
        second.send_signal(signal_module.SIGTERM)
        code, output = finish(second)
    assert code == worker.EXIT_OK, output[-3000:]
    history = signal_history(engine, wallet)
    states = [to for _from, to, _reason in history]
    # The outage is recorded and closes only through reconciliation.
    assert RECONCILING in states, history
    i = states.index(RECONCILING)
    assert states[i:i + 3] == [RECONCILING, RECOVERED, LIVE], history
    assert history[i][2] in (GAP_REASON, "evaluator_gap",
                             "awaiting_verified_reconciliation"), history
    with engine.connect() as connection:
        policy = connection.execute(text(
            "SELECT raw_evidence->>'replay_policy' FROM trader_position_events "
            "WHERE wallet_address = :w"), {"w": wallet}).scalar_one()
    assert policy == "HISTORICAL_NOT_ACTIONABLE"
    assert {r["type"] for r in hl.requests} <= {
        "clearinghouseState", "userFillsByTime"}
    assert {r["path"] for r in hl.requests} <= {"/info"}


@pytest.mark.integration
def test_recovery_after_worker_kill_records_outage(engine, monitored, process_env):
    """SIGKILL (no clean shutdown at all), restart after a gap shorter than
    120 s: the signal goes through RECONCILING before LIVE again."""
    _proxy, hl, launch = process_env
    _owner, wallet = monitored()
    hl.positions[wallet] = [["ETH", "-2", "50"]]
    first = launch(gap_seconds=2)
    assert wait_for(lambda: (stored_signal(engine, wallet) or {}).get(
        "state") == LIVE), "signal never LIVE"
    first.kill()
    first.wait(timeout=10)
    assert wait_for(lambda: not lock_held(engine), timeout=10)
    time.sleep(3)

    second = launch(gap_seconds=2)
    try:
        assert wait_for(lambda: GAP_REASON in {
            r for _f, _t, r in signal_history(engine, wallet)} or "evaluator_gap" in {
            r for _f, _t, r in signal_history(engine, wallet)}), (
            signal_history(engine, wallet))
        assert wait_for(lambda: (stored_signal(engine, wallet) or {}).get(
            "state") == LIVE, timeout=20)
    finally:
        second.send_signal(signal_module.SIGTERM)
        finish(second)
    states = [to for _f, to, _r in signal_history(engine, wallet)]
    i = states.index(RECONCILING)
    assert states[i:i + 3] == [RECONCILING, RECOVERED, LIVE]
    assert event_count(engine, wallet)[0] == 0  # nothing moved: no events


def test_worker_exit_codes_and_entry_point():
    assert worker.EXIT_OK == 0
    assert worker.EXIT_FAILURE != 0
    source = pathlib.Path(worker.__file__).read_text()
    assert "sys.exit(run())" in source


def test_lock_lost_without_stop_request_is_a_failure(monkeypatch):
    """In-process: the loop ends because the heartbeat lost the database;
    run() returns non-zero and records FAILED."""

    class Result:
        def __init__(self, value):
            self.value = value

        def scalar_one(self):
            return self.value

    class Connection:
        def __init__(self):
            self.calls = 0

        def execute(self, *_args, **_kwargs):
            self.calls += 1
            return Result(4242 if self.calls == 1 else True)

        def commit(self):
            pass

        def close(self):
            pass

    class Engine:
        def connect(self):
            return Connection()

        def dispose(self):
            pass

    written: list[tuple] = []

    def fake_heartbeat_loop(_engine, _pid, _started, stop_event):
        worker._mark_lock_lost("OperationalError: connection refused")

    monkeypatch.setattr(worker, "STOP", False)
    monkeypatch.setattr(worker.signal, "signal", lambda *_a: None)
    monkeypatch.setattr(worker, "get_settings", lambda: object())
    monkeypatch.setattr(worker, "create_engine_from_settings", lambda _s: Engine())
    monkeypatch.setattr(worker, "create_session_factory", lambda _e: object())
    monkeypatch.setattr(worker, "configure_rate_limit_store", lambda *_a, **_k: None)
    monkeypatch.setattr(worker, "_heartbeat_loop", fake_heartbeat_loop)
    monkeypatch.setattr(
        worker, "_write_terminal_state",
        lambda _e, state, _pid, _s, error=None: written.append((state, error)))
    monkeypatch.setattr(worker, "check_lock", lambda *_a: None)
    monkeypatch.setattr(worker, "pending_releases", lambda _f: [])
    monkeypatch.setattr(worker, "pending_activations", lambda _f: [])
    monkeypatch.setattr(worker, "active_wallets", lambda _f: [])
    monkeypatch.setattr(worker, "run_evidence_producers", lambda *_a, **_k: {})
    monkeypatch.setattr(worker, "POLL_SECONDS", 0.05)

    try:
        assert worker.run() == worker.EXIT_FAILURE
    finally:
        worker.LOCK_LOST.clear()
        monkeypatch.setattr(worker, "LOCK_LOST_REASON", None)
    assert written == [("FAILED", "OperationalError: connection refused")]


# ---------------------------------------------------------------------------
# Task 2 - recovery state consistency (pure transitions)
# ---------------------------------------------------------------------------


def _obs(now, *, reconciled_age=1.0, gap_started_age=None, gap_detected_age=None,
         reconciliation="VERIFIED", backfill_pending=False):
    def at(age):
        return None if age is None else now - timedelta(seconds=age)

    return SignalObservation(
        transport="CONNECTED", freshness="FRESH", reconciliation=reconciliation,
        reconciled_at=at(reconciled_age) if reconciliation == "VERIFIED" else None,
        backfill_pending=backfill_pending,
        recovery_gap_started_at=at(gap_started_age),
        recovery_gap_detected_at=at(gap_detected_age),
    )


def _live(now, evaluated_age):
    stamp = now - timedelta(seconds=evaluated_age)
    return SignalRecord(state=LIVE, entered_at=stamp - timedelta(minutes=5),
                        evaluated_at=stamp)


def test_evaluator_gap_aligned_with_catch_up_threshold():
    defaults = load_thresholds(environ={})
    assert defaults.reconciliation_gap_seconds == 60
    assert _gap_seconds(defaults) == 60  # was reconciliation_stale_seconds (120)
    longer = load_thresholds(environ={"FOMOCOPY_RECONCILIATION_GAP_SECONDS": "300"})
    assert _gap_seconds(longer) == longer.reconciliation_stale_seconds == 120


def test_short_outage_gap_opens_outage_and_recovers_only_after_reconciliation():
    now = datetime.now(UTC)
    gap = 60
    # Evaluated 10 s ago (no evaluator gap), the worker just backfilled a
    # 40 s checkpoint gap and verified it 1 s ago.
    first = next_signal_state(
        _live(now, 10),
        _obs(now, reconciled_age=1, gap_started_age=40, gap_detected_age=2),
        now, evaluator_gap_seconds=gap,
    )
    assert first.state == RECONCILING
    assert first.reason == GAP_REASON
    assert first.outage_started_at == now - timedelta(seconds=40)
    assert first.recovery_started_at == now
    # Never LIVE / RECOVERED from the backfill that happened before the
    # recovery started.
    t1 = now + timedelta(seconds=10)
    second = next_signal_state(
        first,
        _obs(t1, reconciled_age=11, gap_started_age=50, gap_detected_age=12),
        t1, evaluator_gap_seconds=gap,
    )
    assert second.state == RECONCILING
    # A reconciliation newer than the recovery start: RECOVERED, then LIVE.
    t2 = t1 + timedelta(seconds=10)
    third = next_signal_state(
        second, _obs(t2, reconciled_age=1, gap_started_age=60, gap_detected_age=22),
        t2, evaluator_gap_seconds=gap,
    )
    assert third.state == RECOVERED
    t3 = t2 + timedelta(seconds=10)
    fourth = next_signal_state(
        third, _obs(t3, reconciled_age=1, gap_started_age=70, gap_detected_age=32),
        t3, evaluator_gap_seconds=gap,
    )
    assert fourth.state == LIVE
    assert fourth.outage_started_at is None


def test_gap_detected_before_last_evaluation_is_not_a_new_outage():
    now = datetime.now(UTC)
    record = next_signal_state(
        _live(now, 10),
        _obs(now, reconciled_age=1, gap_started_age=600, gap_detected_age=500),
        now, evaluator_gap_seconds=60,
    )
    assert record.state == LIVE


def test_long_outage_over_120_seconds_is_an_evaluator_gap():
    now = datetime.now(UTC)
    record = next_signal_state(
        _live(now, 150), _obs(now, reconciled_age=1), now,
        evaluator_gap_seconds=_gap_seconds(EvidenceThresholds()),
    )
    assert record.state == RECONCILING
    assert record.reason == "evaluator_gap"
    assert record.outage_started_at == now - timedelta(seconds=150)


def test_outage_between_catch_up_and_stale_threshold_is_recorded():
    """The demonstrated defect: 60-120 s gaps used to stay LIVE."""
    now = datetime.now(UTC)
    record = next_signal_state(
        _live(now, 90), _obs(now, reconciled_age=1), now,
        evaluator_gap_seconds=_gap_seconds(EvidenceThresholds()),
    )
    assert record.state == RECONCILING


def test_new_gap_during_recovery_restarts_recovery():
    now = datetime.now(UTC)
    outage = now - timedelta(seconds=30)
    prev = SignalRecord(state=RECOVERED, entered_at=now - timedelta(seconds=5),
                        evaluated_at=now - timedelta(seconds=5),
                        outage_started_at=outage,
                        recovery_started_at=now - timedelta(seconds=20))
    record = next_signal_state(
        prev, _obs(now, reconciled_age=2, gap_started_age=4, gap_detected_age=3),
        now, evaluator_gap_seconds=60,
    )
    assert record.state == RECONCILING
    assert record.outage_started_at == outage
    assert record.recovery_started_at == now


def test_failed_backfill_after_gap_is_backfilling_never_recovered():
    now = datetime.now(UTC)
    record = next_signal_state(
        _live(now, 10),
        _obs(now, reconciliation="UNAVAILABLE", backfill_pending=True,
             gap_started_age=40, gap_detected_age=1),
        now, evaluator_gap_seconds=60,
    )
    assert record.state == SIG_BACKFILLING
    assert record.outage_started_at == now - timedelta(seconds=40)


def test_market_feed_freshness_rules_unchanged():
    now = datetime.now(UTC)
    from app.services.feed_freshness import load_policies
    policy = load_policies(environ={}, thresholds=T)[MARKET_DATA_FEED]
    obs = market_observation({
        "socket_state": "CONNECTED", "last_message_at": now,
        "last_published_at": now, "last_connected_at": None,
        "last_disconnected_at": None, "disconnect_count": 0,
    }, now, policy, T)
    assert obs.recovery_gap_started_at is None
    assert obs.recovery_gap_detected_at is None
    assert obs.freshness == "FRESH"


# ---------------------------------------------------------------------------
# Task 2 - persisted evidence, transitions, audit, health (PostgreSQL)
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_recovery_gap_audit_record_and_no_false_healthy(tx, lock_pid, monkeypatch):
    now, wallet = seed_ready(tx, lock_pid, monkeypatch)
    evaluate(tx, now)
    assert signal(tx, SOURCE_USER_FEED, wallet)["state"] == LIVE
    assert global_health_evidence(tx, feed_status="VERIFIED", now=now)[
        "state"] == "HEALTHY"

    # 10 s later the worker backfilled a 45 s checkpoint gap (shorter than
    # both the catch-up and the stale thresholds' sum) and verified it.
    t1 = now + timedelta(seconds=10)
    gap_start = t1 - timedelta(seconds=45)
    record_recovery_gap(tx, wallet, gap_started_at=gap_start,
                        detected_at=t1 - timedelta(seconds=1))
    tx.execute(text("""
        UPDATE wallet_source_evidence SET reconciliation_checked_at = :t,
            reconciliation_method = 'FILL_BACKFILL', last_success_at = :t,
            last_attempt_at = :t, last_source_time = :t
        WHERE wallet_address = :w
    """), {"t": t1 - timedelta(seconds=1), "w": wallet})
    set_market(tx, t1)
    evaluate(tx, t1)
    row = signal(tx, SOURCE_USER_FEED, wallet)
    assert row["state"] == RECONCILING
    assert row["reason"] == GAP_REASON
    assert row["outage_started_at"] == gap_start
    audit = tx.execute(text("""
        SELECT from_state, to_state, reason, evidence
        FROM signal_state_transitions
        WHERE feed_class = 'SOURCE_USER_FEED' AND subject_key = :w ORDER BY id
    """), {"w": wallet}).mappings().all()
    assert (audit[-1]["from_state"], audit[-1]["to_state"]) == (LIVE, RECONCILING)
    assert audit[-1]["reason"] == GAP_REASON
    evidence = audit[-1]["evidence"]
    assert evidence["recovery_gap_started_at"] is not None
    health = global_health_evidence(tx, feed_status="VERIFIED", now=t1)
    assert health["state"] != "HEALTHY"
    assert health["execution_readiness_state"] != "FOUNDATION_READY"
    assert health["execution"] == "DISABLED"

    # Continuous reconciliation after the recovery started: RECOVERED, LIVE.
    t2 = t1 + timedelta(seconds=10)
    tx.execute(text("""
        UPDATE wallet_source_evidence SET reconciliation_checked_at = :t,
            reconciliation_method = 'CONTINUOUS_SNAPSHOT', last_success_at = :t,
            last_attempt_at = :t, last_source_time = :t
        WHERE wallet_address = :w
    """), {"t": t2 - timedelta(seconds=1), "w": wallet})
    set_market(tx, t2)
    evaluate(tx, t2)
    assert signal(tx, SOURCE_USER_FEED, wallet)["state"] == RECOVERED
    t3 = t2 + timedelta(seconds=10)
    tx.execute(text("""
        UPDATE wallet_source_evidence SET reconciliation_checked_at = :t,
            last_success_at = :t, last_attempt_at = :t, last_source_time = :t
        WHERE wallet_address = :w
    """), {"t": t3 - timedelta(seconds=1), "w": wallet})
    set_market(tx, t3)
    evaluate(tx, t3)
    assert signal(tx, SOURCE_USER_FEED, wallet)["state"] == LIVE
    assert transitions(tx, SOURCE_USER_FEED, wallet)[-3:] == [
        (LIVE, RECONCILING), (RECONCILING, RECOVERED), (RECOVERED, LIVE)]


@pytest.mark.integration
def test_worker_backfill_persists_gap_on_success_and_failure(
    engine, factory, monitored, monkeypatch
):
    """observe_one writes the gap evidence in the backfill transaction,
    whether the backfill succeeds or fails; no duplicate events."""
    owner, wallet = monitored()
    checkpoint = datetime.now(UTC) - timedelta(seconds=90)  # 60 < gap < 120
    seed_checkpoint(factory, wallet, [("BTC", "LONG", "1", "100")], checkpoint)
    current = snapshot(wallet, [("BTC", "LONG", "2", "100")])

    def failing(_w, _s, _e):
        raise RuntimeError("Hyperliquid public info unavailable")

    monkeypatch.setattr(worker, "fetch_account_snapshot", lambda _w: current)
    failed = worker.observe_one(factory, owner, wallet, fills_reader=failing)
    assert failed["observation_status"] == "RECONCILIATION_UNAVAILABLE"
    row = wallet_row(engine, wallet)
    assert row["reconciliation_status"] == "UNAVAILABLE"
    assert abs((row["recovery_gap_started_at"] - checkpoint).total_seconds()) < 0.01
    first_detected = row["recovery_gap_detected_at"]
    assert first_detected is not None

    with engine.begin() as connection:
        connection.execute(text(
            "UPDATE wallet_source_evidence SET backfill_next_attempt_at = "
            "now() - interval '1 second' WHERE wallet_address = :w"), {"w": wallet})
    fills = [fill("881", "BTC", "B", "1", "100", checkpoint + timedelta(seconds=5))]
    ok = worker.observe_one(factory, owner, wallet,
                            fills_reader=lambda _w, _s, _e: list(fills))
    assert ok["observation_status"] == "RECONCILED_BACKFILL"
    row = wallet_row(engine, wallet)
    assert row["reconciliation_status"] == "VERIFIED"
    assert row["recovery_gap_detected_at"] >= first_detected
    assert abs((row["recovery_gap_started_at"] - checkpoint).total_seconds()) < 0.01
    assert len(events(factory, wallet)) == 1

    again = worker.observe_one(factory, owner, wallet,
                               fills_reader=lambda _w, _s, _e: list(fills))
    assert again.get("observation_status") != "RECONCILED_BACKFILL"
    assert len(events(factory, wallet)) == 1
    assert wallet_row(engine, wallet)["recovery_gap_detected_at"] == (
        row["recovery_gap_detected_at"])  # continuous: no new gap


@pytest.mark.integration
def test_migration_columns_and_order_constraint(engine):
    wallet = random_wallet()
    now = datetime.now(UTC)
    with engine.connect() as connection:
        with connection.begin():
            connection.execute(text(
                "INSERT INTO wallet_source_evidence (wallet_address, updated_at, "
                "recovery_gap_started_at, recovery_gap_detected_at) "
                "VALUES (:w, :n, :s, :d)"),
                {"w": wallet, "n": now, "s": now - timedelta(seconds=5), "d": now})
            connection.execute(text(
                "DELETE FROM wallet_source_evidence WHERE wallet_address = :w"),
                {"w": wallet})
        with pytest.raises(Exception, match="recovery_gap_order"):
            with connection.begin():
                connection.execute(text(
                    "INSERT INTO wallet_source_evidence (wallet_address, updated_at, "
                    "recovery_gap_started_at, recovery_gap_detected_at) "
                    "VALUES (:w, :n, :s, :d)"),
                    {"w": wallet, "n": now, "s": now, "d": now - timedelta(seconds=5)})


def test_recovery_fixes_expose_no_trading_operations():
    for module_path in (worker.__file__,
                        __import__("app.services.backfill_retry",
                                   fromlist=["x"]).__file__,
                        __import__("app.services.signal_state",
                                   fromlist=["x"]).__file__):
        source = pathlib.Path(module_path).read_text().lower()
        for forbidden in ("/exchange", "place_order", "sign_l1_action",
                          "private_key", "cancel_order"):
            assert forbidden not in source, (module_path, forbidden)
