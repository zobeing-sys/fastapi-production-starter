"""Scheduled Nansen Top 100 refresh (Prompt 2B sections 3-4).

Runs as its own process, separate from the authoritative position worker,
so Nansen latency or failure can never delay heartbeat, monitoring,
reconciliation or recovery work (Prompt 2E section 23: Nansen refresh is
the lowest priority). It never touches watchlist, consent or position data.

Each tick only calls run_discovery_once(trigger="SCHEDULED"). Whether a
Nansen request is actually sent is decided there, from configuration and
durable PostgreSQL refresh records: enablement, manual budget confirmation,
declared per-request cost, the 30-60 minute refresh interval, the rolling
24-hour credit budget and the single-refresh advisory lock. A tick that is
not due costs one database read and no Nansen credits.

Start with: python -m app.workers.trader_discovery_worker

OBSERVATION ONLY. NO TRADING. NO SIGNING. NO ORDERS.
"""

from __future__ import annotations

import logging
import signal
import time

from sqlalchemy.orm import sessionmaker

from app.core.config import get_settings
from app.db.session import create_engine_from_settings
from app.services.trader_discovery import run_discovery_once

LOG = logging.getLogger("fomocopy.trader_discovery_worker")

# How often the scheduler checks whether a refresh is due. The refresh
# interval itself is NANSEN_DISCOVERY_REFRESH_MINUTES (default 60).
TICK_SECONDS = 60

STOP = False


def request_stop(_signum: int, _frame: object) -> None:
    global STOP
    STOP = True


def run_scheduler_tick(engine, session_factory, **kwargs) -> dict:
    """Run one scheduled refresh attempt. Never raises."""
    try:
        result = run_discovery_once(
            engine,
            session_factory,
            trigger="SCHEDULED",
            **kwargs,
        )
    except Exception as exc:  # noqa: BLE001 - the scheduler must keep running
        LOG.exception("Scheduled discovery tick failed")
        return {"result": "TICK_FAILED", "error": type(exc).__name__}
    # Results carry counts and statuses only, never the API key.
    LOG.info(
        "Scheduled discovery result=%s saved=%s",
        result.get("result"),
        result.get("records_saved"),
    )
    return result


def run() -> None:
    global STOP
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)
    engine = create_engine_from_settings(get_settings())
    session_factory = sessionmaker(bind=engine, expire_on_commit=False)
    try:
        while not STOP:
            run_scheduler_tick(engine, session_factory)
            deadline = time.monotonic() + TICK_SECONDS
            while not STOP and time.monotonic() < deadline:
                time.sleep(min(0.5, max(0, deadline - time.monotonic())))
    finally:
        engine.dispose()
        STOP = False


if __name__ == "__main__":
    run()
