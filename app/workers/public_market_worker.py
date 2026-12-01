"""FomoCopy public market worker. No trading or signing."""

import asyncio
import json
import logging
import os
import socket
from datetime import datetime, timezone

from sqlalchemy import create_engine, text
from websockets.asyncio.client import connect


WS_URL = "wss://api.hyperliquid.xyz/ws"

WORKER_ID = "public-market-primary"
ROLE = "market_data"
INSTANCE_ID = socket.gethostname()

LOCK_A = 74021
LOCK_B = 1

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
)

log = logging.getLogger("fomocopy-market-worker")


def now():
    return datetime.now(timezone.utc)


def database_engine():
    url = os.environ["DATABASE_URL"]

    if url.startswith("postgres://"):
        url = "postgresql+psycopg://" + url[len("postgres://"):]

    elif url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://"):]

    return create_engine(
        url,
        pool_pre_ping=True,
        connect_args={
            "sslmode": os.getenv("DATABASE_SSL_MODE", "require")
        },
    )


def write_state(
    engine,
    state,
    message_count,
    error=None,
    connected=False,
):
    timestamp = now()

    with engine.begin() as db:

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
                        :role,
                        :instance,
                        'ACTIVE',
                        :ts,
                        CAST(:meta AS jsonb)
                    )
                ON CONFLICT (id)
                DO UPDATE SET
                    instance_id = EXCLUDED.instance_id,
                    state = 'ACTIVE',
                    heartbeat_at = EXCLUDED.heartbeat_at,
                    metadata = EXCLUDED.metadata
            """),
            {
                "id": WORKER_ID,
                "role": ROLE,
                "instance": INSTANCE_ID,
                "ts": timestamp,
                "meta": json.dumps({
                    "messages": message_count,
                    "websocket_state": state,
                }),
            },
        )

        db.execute(
            text("""
                UPDATE system_connections
                SET
                    state = :state,
                    last_checked_at = :ts,
                    last_connected_at =
                        CASE
                            WHEN :connected THEN :ts
                            ELSE last_connected_at
                        END,
                    last_error = :error,
                    updated_at = :ts
                WHERE id = 'hyperliquid_websocket'
            """),
            {
                "state": state,
                "ts": timestamp,
                "connected": connected,
                "error": error,
            },
        )

        db.execute(
            text("""
                INSERT INTO service_health
                    (
                        service,
                        state,
                        detail,
                        checked_at
                    )
                VALUES
                    (
                        'hyperliquid_websocket',
                        :state,
                        CAST(:detail AS jsonb),
                        :ts
                    )
            """),
            {
                "state": state,
                "detail": json.dumps({
                    "message_count": message_count,
                    "instance_id": INSTANCE_ID,
                }),
                "ts": timestamp,
            },
        )


async def monitor(engine):
    count = 0
    delay = 2

    while True:

        try:
            write_state(engine, "CONNECTING", count)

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

                while True:
                    frame = json.loads(
                        await asyncio.wait_for(
                            ws.recv(),
                            timeout=35,
                        )
                    )

                    if frame.get("channel") != "allMids":
                        continue

                    if not frame.get("data", {}).get("mids"):
                        continue

                    count += 1

                    write_state(
                        engine,
                        "CONNECTED",
                        count,
                        connected=True,
                    )

                    delay = 2

        except asyncio.CancelledError:
            raise

        except Exception as exc:
            log.warning(
                "WebSocket interrupted: %s",
                type(exc).__name__,
            )

            write_state(
                engine,
                "DEGRADED",
                count,
                error=type(exc).__name__,
            )

            await asyncio.sleep(delay)

            delay = min(delay * 2, 30)


def main():
    engine = database_engine()
    lock_connection = engine.connect()
    acquired = False

    try:
        acquired = lock_connection.execute(
            text(
                "SELECT pg_try_advisory_lock(:a, :b)"
            ),
            {
                "a": LOCK_A,
                "b": LOCK_B,
            },
        ).scalar_one()

        lock_connection.commit()

        if not acquired:
            log.error(
                "Another public market worker holds the lock"
            )
            raise SystemExit(1)

        with engine.begin() as db:
            db.execute(
                text("""
                    UPDATE worker_registry
                    SET state = 'STOPPED'
                    WHERE role = :role
                    AND state = 'ACTIVE'
                """),
                {"role": ROLE},
            )

        log.info("Public market worker started")

        asyncio.run(monitor(engine))

    finally:
        try:
            if acquired:
                with engine.begin() as db:
                    db.execute(
                        text("""
                            UPDATE worker_registry
                            SET state = 'STOPPED'
                            WHERE id = :id
                        """),
                        {"id": WORKER_ID},
                    )

                    db.execute(
                        text("""
                            UPDATE system_connections
                            SET
                                state = 'DEGRADED',
                                last_error = 'Worker stopped',
                                updated_at = now()
                            WHERE id = 'hyperliquid_websocket'
                        """)
                    )

        finally:
            lock_connection.close()
            engine.dispose()


if __name__ == "__main__":
    main()
