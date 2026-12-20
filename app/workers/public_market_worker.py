"""FomoCopy public market worker. No trading or signing."""

import asyncio
import json
import logging
import os
import signal
import socket
import uuid

from time import monotonic

from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError, PendingRollbackError
from websockets.asyncio.client import connect

from app.core.reference_clock import (
    calibrate,
    db_now,
    local_clock_evidence,
    reference_now,
)
from app.services.clock_health import sync_local_clock_drift


WS_URL = "wss://api.hyperliquid.xyz/ws"

WORKER_ID = "public-market-primary"
FEED_CHANNEL = "allMids"
FEED_KEY = f"hyperliquid_ws:{FEED_CHANNEL}"
ROLE = "market_data"

INSTANCE_ID = (
    f"{socket.gethostname()}-{uuid.uuid4().hex[:12]}"
)

LOCK_KEY = 74021001

# Backoff between attempts to reacquire the database session and the
# advisory lock after a PostgreSQL disconnect.
DB_RETRY_MIN_SECONDS = 1
DB_RETRY_MAX_SECONDS = 30


class DatabaseUnavailable(RuntimeError):
    """The database connection, or the advisory-lock session, was lost.

    The worker does not crash on it: it drops the broken connection, waits,
    reacquires its advisory lock on a fresh connection and resumes.
    """


class LockBusy(RuntimeError):
    """Another market-data worker holds the advisory lock."""

HEARTBEAT_SECONDS = 10
STALE_SECONDS = 45
# Socket states that mean the transport is lost (zombie sockets are closed
# by monitor() and published as DEGRADED).
LOST_SOCKET_STATES = ("DEGRADED", "FAILED", "UNAVAILABLE", "DISCONNECTED")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
)

log = logging.getLogger("fomocopy.market")


def utc_now():
    """Internal "now": PostgreSQL reference time (see app.core.reference_clock).

    Frame arrival times are taken without a database round trip, so they use
    this container's clock corrected by its measured offset to PostgreSQL;
    each heartbeat recalibrates that offset.
    """
    return reference_now()


def create_database_engine():
    url = os.environ["DATABASE_URL"]

    if url.startswith("postgres://"):
        url = (
            "postgresql+psycopg://"
            + url[len("postgres://"):]
        )

    elif url.startswith("postgresql://"):
        url = (
            "postgresql+psycopg://"
            + url[len("postgresql://"):]
        )

    return create_engine(
        url,
        pool_pre_ping=True,
    )


def publish_state(
    engine,
    lock_connection,
    backend_pid,
    state,
    message_count,
    last_message,
    error=None,
):
    try:
        _publish_state(
            engine,
            lock_connection,
            backend_pid,
            state,
            message_count,
            last_message,
            error,
        )
    except (DBAPIError, PendingRollbackError) as exc:
        raise DatabaseUnavailable(type(exc).__name__) from exc


def _publish_state(
    engine,
    lock_connection,
    backend_pid,
    state,
    message_count,
    last_message,
    error,
):
    current_pid = lock_connection.execute(
        text("SELECT pg_backend_pid()")
    ).scalar_one()

    lock_connection.commit()

    if current_pid != backend_pid:
        raise DatabaseUnavailable(
            "Database advisory-lock session lost"
        )

    worker_state = (
        "ACTIVE"
        if state == "CONNECTED"
        else "STANDBY"
    )

    def metadata_json(local_clock):
        return json.dumps({
            "message_count": message_count,
            "last_message_at": (
                last_message.isoformat()
                if last_message
                else None
            ),
            "socket_state": state,
            "local_clock": local_clock,
        })

    if state in (
        "DEGRADED",
        "FAILED",
        "UNAVAILABLE",
    ):
        error = (
            error or "Market feed disconnected"
        )[:500]

    with engine.begin() as db:
        # Heartbeat and feed rows are aged by other processes: stamp them
        # with the PostgreSQL reference clock (this also recalibrates the
        # offset used for frame arrival times).
        timestamp = db_now(db)
        local_clock = local_clock_evidence()
        metadata = metadata_json(local_clock)

        db.execute(
            text("""
                INSERT INTO worker_registry
                (
                    id,
                    role,
                    instance_id,
                    state,
                    heartbeat_at,
                    metadata
                )
                VALUES
                (
                    :id,
                    'market_data',
                    :instance,
                    :worker_state,
                    :stamp,
                    CAST(:metadata AS jsonb)
                )
                ON CONFLICT (id)
                DO UPDATE SET
                    instance_id = EXCLUDED.instance_id,
                    state = EXCLUDED.state,
                    heartbeat_at = EXCLUDED.heartbeat_at,
                    metadata = EXCLUDED.metadata
            """),
            {
                "id": WORKER_ID,
                "instance": INSTANCE_ID,
                "worker_state": worker_state,
                "stamp": timestamp,
                "metadata": metadata,
            },
        )

        # Feed-specific freshness: a connected socket is not evidence that
        # this channel is still delivering data.
        db.execute(
            text("""
                INSERT INTO market_feed_freshness
                    (feed_key, source, channel, producer, socket_state,
                     last_message_at, message_count, last_published_at,
                     updated_at, last_connected_at, last_disconnected_at,
                     disconnect_count)
                VALUES
                    (:feed_key, 'hyperliquid_ws', :channel, :producer,
                     :socket_state, :last_message, :count, :stamp, :stamp,
                     CASE WHEN :socket_state = 'CONNECTED'
                          THEN CAST(:stamp AS timestamptz) END,
                     CASE WHEN :socket_state IN ('DEGRADED','FAILED','UNAVAILABLE','DISCONNECTED')
                          THEN CAST(:stamp AS timestamptz) END,
                     CASE WHEN :socket_state IN ('DEGRADED','FAILED','UNAVAILABLE','DISCONNECTED') THEN 1 ELSE 0 END)
                ON CONFLICT (feed_key) DO UPDATE SET
                    producer = EXCLUDED.producer,
                    socket_state = EXCLUDED.socket_state,
                    -- Connection events: a reconnect between two signal
                    -- evaluations must still be visible as an outage.
                    last_connected_at = CASE
                        WHEN EXCLUDED.socket_state = 'CONNECTED'
                         AND market_feed_freshness.socket_state
                             IS DISTINCT FROM 'CONNECTED'
                        THEN EXCLUDED.updated_at
                        ELSE market_feed_freshness.last_connected_at END,
                    last_disconnected_at = CASE
                        WHEN EXCLUDED.socket_state IN ('DEGRADED','FAILED','UNAVAILABLE','DISCONNECTED')
                         AND COALESCE(market_feed_freshness.socket_state, '') NOT IN ('DEGRADED','FAILED','UNAVAILABLE','DISCONNECTED')
                        THEN EXCLUDED.updated_at
                        ELSE market_feed_freshness.last_disconnected_at END,
                    disconnect_count = market_feed_freshness.disconnect_count
                        + CASE WHEN EXCLUDED.socket_state IN ('DEGRADED','FAILED','UNAVAILABLE','DISCONNECTED')
                                AND COALESCE(market_feed_freshness.socket_state, '')
                                    NOT IN ('DEGRADED','FAILED','UNAVAILABLE','DISCONNECTED')
                               THEN 1 ELSE 0 END,
                    last_message_at = GREATEST(
                        market_feed_freshness.last_message_at,
                        EXCLUDED.last_message_at),
                    message_count = EXCLUDED.message_count,
                    last_published_at = EXCLUDED.last_published_at,
                    updated_at = EXCLUDED.updated_at
            """),
            {
                "feed_key": FEED_KEY,
                "channel": FEED_CHANNEL,
                "producer": WORKER_ID,
                "socket_state": state,
                "last_message": last_message,
                "count": message_count,
                "stamp": timestamp,
            },
        )

        db.execute(
            text("""
                UPDATE system_connections
                SET
                    state = :state,
                    last_checked_at = :stamp,
                    last_connected_at =
                        CASE
                            WHEN :connected
                            THEN :stamp
                            ELSE last_connected_at
                        END,
                    last_error = :error,
                    updated_at = :stamp
                WHERE id = 'hyperliquid_websocket'
            """),
            {
                "state": state,
                "stamp": timestamp,
                "connected": state == "CONNECTED",
                "error": error,
            },
        )

        sync_local_clock_drift(
            db, producer=WORKER_ID, evidence=local_clock, stamp=timestamp,
        )


async def monitor(
    engine,
    lock_connection,
    backend_pid,
    stop,
):
    message_count = 0
    backoff = 2

    while not stop.is_set():

        last_message = None

        try:
            publish_state(
                engine,
                lock_connection,
                backend_pid,
                "CONNECTING",
                message_count,
                None,
            )

            async with connect(
                WS_URL,
                open_timeout=10,
                close_timeout=5,
                ping_interval=20,
                ping_timeout=15,
            ) as ws:

                await ws.send(
                    json.dumps({
                        "method": "subscribe",
                        "subscription": {
                            "type": "allMids"
                        },
                    })
                )

                last_write = monotonic()
                subscribed_at = monotonic()

                while not stop.is_set():

                    try:
                        raw = await asyncio.wait_for(
                            ws.recv(),
                            timeout=HEARTBEAT_SECONDS,
                        )

                        frame = json.loads(raw)

                        if (
                            frame.get("channel") == "allMids"
                            and frame.get(
                                "data", {}
                            ).get("mids")
                        ):
                            message_count += 1
                            last_message = utc_now()
                            backoff = 2

                    except asyncio.TimeoutError:
                        pass

                    age = (
                        (
                            utc_now() - last_message
                        ).total_seconds()
                        if last_message
                        else None
                    )

                    if (
                        age is None
                        and monotonic() - subscribed_at
                        > STALE_SECONDS
                    ):
                        raise TimeoutError(
                            "No public market frames"
                        )

                    if (
                        age is not None
                        and age > STALE_SECONDS
                    ):
                        raise TimeoutError(
                            "Market frames stale"
                        )

                    if (
                        monotonic() - last_write
                        >= HEARTBEAT_SECONDS
                    ):
                        state = (
                            "CONNECTED"
                            if (
                                age is not None
                                and age <= STALE_SECONDS
                            )
                            else "CONNECTING"
                        )

                        publish_state(
                            engine,
                            lock_connection,
                            backend_pid,
                            state,
                            message_count,
                            last_message,
                        )

                        last_write = monotonic()

        except asyncio.CancelledError:
            raise

        except DatabaseUnavailable:
            # The lock session is gone: no state can be published on it.
            # main() reconnects and reacquires the lock.
            raise

        except Exception as exc:

            log.warning(
                "Market connection interrupted: %s",
                type(exc).__name__,
            )

            publish_state(
                engine,
                lock_connection,
                backend_pid,
                "DEGRADED",
                message_count,
                last_message,
                error=type(exc).__name__,
            )

            try:
                await asyncio.wait_for(
                    stop.wait(),
                    timeout=backoff,
                )

            except asyncio.TimeoutError:
                pass

            backoff = min(backoff * 2, 30)


def _close_quietly(connection):
    if connection is None:
        return
    try:
        connection.invalidate()
    except Exception:
        pass
    try:
        connection.close()
    except Exception:
        pass


def acquire_lock(engine):
    """Open a dedicated connection and take the advisory lock on it.

    Returns (connection, backend_pid). Raises LockBusy when another worker
    holds the lock, DatabaseUnavailable when PostgreSQL cannot be reached.
    """
    connection = None
    try:
        connection = engine.connect()
        backend_pid = connection.execute(
            text("SELECT pg_backend_pid()")
        ).scalar_one()
        acquired = bool(
            connection.execute(
                text("SELECT pg_try_advisory_lock(:key)"),
                {"key": LOCK_KEY},
            ).scalar_one()
        )
        connection.commit()
    except (DBAPIError, PendingRollbackError) as exc:
        _close_quietly(connection)
        raise DatabaseUnavailable(type(exc).__name__) from exc
    if not acquired:
        _close_quietly(connection)
        raise LockBusy("Another market-data worker holds the lock")
    return connection, backend_pid


async def supervise(engine, stop, held):
    """Hold the lock and run the feed; survive PostgreSQL disconnects.

    On DatabaseUnavailable the broken connection is dropped, and the lock is
    reacquired on a fresh connection after a bounded backoff. While another
    worker holds the lock (LockBusy), this one waits as a standby and retries
    with the same backoff: during a rolling deploy the previous container
    still holds the lock for a few seconds, and the advisory lock alone keeps
    a single active worker.
    """
    backoff = DB_RETRY_MIN_SECONDS
    first = True
    standby = False
    while not stop.is_set():
        connection = None
        try:
            connection, backend_pid = acquire_lock(engine)
            held["acquired"] = True
            if standby:
                log.info("Advisory lock acquired after standby")
            elif not first:
                log.info("Database session and advisory lock reacquired")
            first = False
            standby = False
            backoff = DB_RETRY_MIN_SECONDS
            await monitor(engine, connection, backend_pid, stop)
        except LockBusy:
            if not standby:
                log.info("Another market-data worker holds the lock; standing by")
            standby = True
            first = False
        except DatabaseUnavailable as exc:
            if first and not held["acquired"]:
                raise
            log.warning(
                "Database unavailable (%s); reconnecting in %ss",
                exc,
                backoff,
            )
        finally:
            _close_quietly(connection)
        if stop.is_set():
            break
        try:
            await asyncio.wait_for(stop.wait(), timeout=backoff)
        except asyncio.TimeoutError:
            pass
        backoff = min(backoff * 2, DB_RETRY_MAX_SECONDS)


def main():
    engine = create_database_engine()
    # Measure this container's offset to the PostgreSQL reference clock
    # before the first frame arrival time is taken; every heartbeat
    # refreshes it.
    try:
        calibrate(engine)
    except Exception:
        log.exception("Reference clock calibration failed at startup")

    held = {"acquired": False}

    try:
        stop = asyncio.Event()

        async def serve():
            loop = asyncio.get_running_loop()

            for sig in (
                signal.SIGTERM,
                signal.SIGINT,
            ):
                loop.add_signal_handler(
                    sig,
                    stop.set,
                )

            await supervise(engine, stop, held)

        asyncio.run(serve())

    finally:

        if held["acquired"]:
            try:
                with engine.begin() as db:

                    result = db.execute(
                        text("""
                            UPDATE worker_registry
                            SET state = 'STOPPED'
                            WHERE id = :id
                            AND instance_id = :instance
                        """),
                        {
                            "id": WORKER_ID,
                            "instance": INSTANCE_ID,
                        },
                    )

                    if result.rowcount:
                        db.execute(
                            text("""
                                UPDATE system_connections
                                SET
                                    state = 'DEGRADED',
                                    last_error = 'Worker stopped',
                                    updated_at = now()
                                WHERE id =
                                    'hyperliquid_websocket'
                            """)
                        )

            except Exception:
                log.exception(
                    "Shutdown state could not be saved"
                )

        engine.dispose()


if __name__ == "__main__":
    main()
