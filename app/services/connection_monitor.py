"""Read-only Hyperliquid connectivity probe for FomoCopy 2A."""

import asyncio
import json
from datetime import datetime, timezone

from sqlalchemy import text
from websockets.asyncio.client import connect


WS_URL = "wss://api.hyperliquid.xyz/ws"


def utc_now():
    return datetime.now(timezone.utc)


async def probe_hyperliquid_ws() -> dict:
    """Test one public WebSocket connection."""

    async with connect(
        WS_URL,
        open_timeout=10,
        close_timeout=5,
    ) as ws:

        await ws.send(
            json.dumps({
                "method": "subscribe",
                "subscription": {
                    "type": "allMids"
                },
            })
        )

        for _ in range(5):
            message = json.loads(
                await asyncio.wait_for(
                    ws.recv(),
                    timeout=15,
                )
            )

            if message.get("channel") == "allMids":
                count = len(
                    message.get("data", {})
                    .get("mids", {})
                )

                if count > 0:
                    return {
                        "success": True,
                        "market_count": count,
                    }

        return {
            "success": False,
            "reason": "No market data received",
        }


def record_probe(engine, result: dict) -> None:
    """Record the test without claiming permanent monitoring."""

    success = bool(result.get("success"))

    state = "DEGRADED" if success else "FAILED"

    reason = (
        "Temporary public WebSocket probe passed; "
        "no persistent worker"
        if success
        else str(result.get("reason", "Probe failed"))[:500]
    )

    now = utc_now()

    with engine.begin() as connection:

        connection.execute(
            text("""
                UPDATE system_connections
                SET
                    state = :state,
                    last_checked_at = :now,
                    last_connected_at =
                        CASE
                            WHEN :success THEN :now
                            ELSE last_connected_at
                        END,
                    last_error = :reason,
                    updated_at = :now
                WHERE id = 'hyperliquid_websocket'
            """),
            {
                "state": state,
                "now": now,
                "success": success,
                "reason": reason,
            },
        )

        connection.execute(
            text("""
                INSERT INTO service_health
                    (service, state, detail, checked_at)
                VALUES
                    (
                        'hyperliquid_websocket',
                        :state,
                        CAST(:detail AS jsonb),
                        :now
                    )
            """),
            {
                "state": state,
                "detail": json.dumps(result),
                "now": now,
            },
        )


def run_once(engine) -> dict:
    """Run only when explicitly invoked."""

    try:
        result = asyncio.run(
            probe_hyperliquid_ws()
        )

    except Exception as exc:
        result = {
            "success": False,
            "reason": type(exc).__name__,
        }

    record_probe(engine, result)

    return result
