"""Campaign defect D1: the public market worker survives a PostgreSQL disconnect.

On 2026-12-20 a PostgreSQL restart made the worker crash with
OperationalError (AdminShutdown), then PendingRollbackError. It must instead
drop the broken connection, reacquire its advisory lock and resume.
"""

import asyncio

import pytest
from sqlalchemy.exc import OperationalError, PendingRollbackError

from app.workers import public_market_worker as worker


class _BrokenConnection:
    def __init__(self, exc):
        self.exc = exc
        self.invalidated = False
        self.closed = False

    def execute(self, *_args, **_kwargs):
        raise self.exc

    def commit(self):
        raise self.exc

    def invalidate(self):
        self.invalidated = True

    def close(self):
        self.closed = True


def _admin_shutdown():
    return OperationalError(
        "SELECT pg_backend_pid()", {}, Exception("AdminShutdown")
    )


@pytest.mark.parametrize(
    "exc",
    [
        _admin_shutdown(),
        PendingRollbackError("invalid transaction must be rolled back"),
    ],
)
def test_publish_state_turns_db_loss_into_database_unavailable(exc):
    with pytest.raises(worker.DatabaseUnavailable):
        worker.publish_state(
            None, _BrokenConnection(exc), 123, "CONNECTED", 0, None
        )


def test_monitor_propagates_database_unavailable_without_second_publish(
    monkeypatch,
):
    calls = []

    def failing_publish(*args, **kwargs):
        calls.append(args[3])
        raise worker.DatabaseUnavailable("OperationalError")

    monkeypatch.setattr(worker, "publish_state", failing_publish)

    async def run():
        await worker.monitor(None, object(), 1, asyncio.Event())

    with pytest.raises(worker.DatabaseUnavailable):
        asyncio.run(run())
    # Only the first CONNECTING publish: no DEGRADED write on a dead session.
    assert calls == ["CONNECTING"]


def test_acquire_lock_maps_unreachable_database():
    class Engine:
        def connect(self):
            raise _admin_shutdown()

    with pytest.raises(worker.DatabaseUnavailable):
        worker.acquire_lock(Engine())


def test_supervise_reconnects_and_reacquires_lock(monkeypatch):
    monkeypatch.setattr(worker, "DB_RETRY_MIN_SECONDS", 0.01)
    monkeypatch.setattr(worker, "DB_RETRY_MAX_SECONDS", 0.02)
    connections = []
    acquisitions = iter([
        "ok",                       # initial lock
        worker.DatabaseUnavailable("OperationalError"),  # DB still restarting
        "ok",                       # lock reacquired
    ])

    def fake_acquire(_engine):
        step = next(acquisitions)
        if isinstance(step, Exception):
            raise step
        conn = _BrokenConnection(None)
        connections.append(conn)
        return conn, 100 + len(connections)

    runs = []

    async def fake_monitor(_engine, conn, pid, stop):
        runs.append(pid)
        if len(runs) == 1:
            raise worker.DatabaseUnavailable("AdminShutdown")
        stop.set()

    monkeypatch.setattr(worker, "acquire_lock", fake_acquire)
    monkeypatch.setattr(worker, "monitor", fake_monitor)

    held = {"acquired": False}

    async def run():
        await worker.supervise(None, asyncio.Event(), held)

    asyncio.run(run())

    assert runs == [101, 102]          # monitored, lost DB, monitored again
    assert held["acquired"] is True
    # The broken connection was invalidated and closed, never reused.
    assert connections[0].invalidated and connections[0].closed


def test_supervise_fails_at_startup_when_database_never_reachable(monkeypatch):
    def fake_acquire(_engine):
        raise worker.DatabaseUnavailable("OperationalError")

    monkeypatch.setattr(worker, "acquire_lock", fake_acquire)

    async def run():
        await worker.supervise(None, asyncio.Event(), {"acquired": False})

    with pytest.raises(worker.DatabaseUnavailable):
        asyncio.run(run())


def test_supervise_waits_as_standby_while_another_worker_holds_the_lock(
    monkeypatch,
):
    """Rolling deploy: the old container still holds the lock at startup."""
    monkeypatch.setattr(worker, "DB_RETRY_MIN_SECONDS", 0.01)
    monkeypatch.setattr(worker, "DB_RETRY_MAX_SECONDS", 0.02)
    steps = iter([worker.LockBusy("old container"),
                  worker.LockBusy("old container"), "ok"])
    runs = []

    def fake_acquire(_engine):
        step = next(steps)
        if isinstance(step, Exception):
            raise step
        return _BrokenConnection(None), 9

    async def fake_monitor(_engine, _conn, pid, stop):
        runs.append(pid)
        stop.set()

    monkeypatch.setattr(worker, "acquire_lock", fake_acquire)
    monkeypatch.setattr(worker, "monitor", fake_monitor)
    held = {"acquired": False}

    async def run():
        await worker.supervise(None, asyncio.Event(), held)

    asyncio.run(run())
    assert runs == [9] and held["acquired"] is True


def test_standby_never_monitors_and_stops_on_signal(monkeypatch):
    monkeypatch.setattr(worker, "DB_RETRY_MIN_SECONDS", 0.01)
    monkeypatch.setattr(worker, "DB_RETRY_MAX_SECONDS", 0.02)
    attempts = []

    def fake_acquire(_engine):
        attempts.append(1)
        if len(attempts) == 3:
            stop.set()
        raise worker.LockBusy("held elsewhere")

    async def fake_monitor(*_args):
        raise AssertionError("a standby worker must not monitor")

    monkeypatch.setattr(worker, "acquire_lock", fake_acquire)
    monkeypatch.setattr(worker, "monitor", fake_monitor)
    stop = asyncio.Event()
    held = {"acquired": False}

    async def run():
        await worker.supervise(None, stop, held)

    asyncio.run(run())
    assert len(attempts) == 3 and held["acquired"] is False


def test_real_postgres_session_kill_reacquires_lock(migrated_postgres, monkeypatch):
    """Kill the worker's lock session in PostgreSQL; it must come back."""
    from sqlalchemy import text

    from app.db.session import create_engine_from_settings

    monkeypatch.setattr(worker, "DB_RETRY_MIN_SECONDS", 0.05)
    monkeypatch.setattr(worker, "DB_RETRY_MAX_SECONDS", 0.1)
    engine = create_engine_from_settings(migrated_postgres)
    admin = create_engine_from_settings(migrated_postgres)
    pids = []

    async def monitor_publishing(engine_, conn, pid, stop):
        pids.append(pid)
        if len(pids) == 1:
            with admin.begin() as db:
                db.execute(text("SELECT pg_terminate_backend(:p)"), {"p": pid})
        while not stop.is_set():
            # Real publish path: fails on the killed session.
            worker.publish_state(engine_, conn, pid, "CONNECTED", 1, None)
            if len(pids) >= 2:
                stop.set()
            await asyncio.sleep(0.01)

    monkeypatch.setattr(worker, "monitor", monitor_publishing)
    held = {"acquired": False}
    try:
        asyncio.run(worker.supervise(engine, asyncio.Event(), held))
        assert len(pids) == 2 and pids[0] != pids[1]
        with admin.connect() as db:
            holders = db.execute(text("""
                SELECT count(*) FROM pg_locks
                WHERE locktype = 'advisory' AND objid = :k AND granted
            """), {"k": worker.LOCK_KEY}).scalar_one()
        # supervise() closed its connection on exit, so the lock is released.
        assert holders == 0
    finally:
        engine.dispose()
        admin.dispose()
