"""
FomoCopy V1 - Day-1 Position Monitoring Worker.

PUBLIC POSITION OBSERVATION ONLY.

FOLLOW != MONITORING
MONITORING != TRADING

NO SIGNING.
NO ORDER EXECUTION.
NO FUNDS MOVEMENT.
"""

from __future__ import annotations

import logging
import signal
import socket
import time

from uuid import uuid4

from sqlalchemy import select, text

from app.core.config import get_settings
from app.db.session import (
    create_engine_from_settings,
    create_session_factory,
)
from app.models.trader_watchlist import TraderWatchlist
from app.services.hyperliquid_account_state import (
    fetch_account_snapshot,
)
from app.services.position_snapshot_processor import (
    process_account_snapshot,
)


LOG = logging.getLogger("fomocopy.position_worker")

LOCK_KEY = 74021002

INSTANCE_ID = (
    f"{socket.gethostname()}-{uuid4().hex[:12]}"
)

POLL_SECONDS = 10

MAX_WALLETS = 10

STOP = False


def request_stop(
    _signum: int,
    _frame: object,
) -> None:
    global STOP

    STOP = True


def active_wallets(factory) -> list[tuple[str, str]]:
    """
    Select explicitly ACTIVE monitoring wallets.

    FOLLOWED alone never activates monitoring.

    Fail closed if global capacity is exceeded.
    """

    with factory() as session:
        rows = session.execute(
            select(
                TraderWatchlist.owner_id,
                TraderWatchlist.wallet_address,
            )
            .where(
                TraderWatchlist.status == "ACTIVE"
            )
            .where(
                TraderWatchlist.slot_number.is_not(None)
            )
            .order_by(
                TraderWatchlist.owner_id,
                TraderWatchlist.slot_number,
            )
        ).all()

    wallets = {
        (owner, wallet.lower())
        for owner, wallet in rows
    }

    if len(wallets) > MAX_WALLETS:
        raise RuntimeError(
            "Global monitoring capacity exceeded"
        )

    unique_wallets = {
        wallet
        for _, wallet in wallets
    }

    if len(unique_wallets) != len(wallets):
        raise RuntimeError(
            "Wallet assigned to multiple owners"
        )

    return sorted(wallets)


def still_active(
    factory,
    owner: str,
    wallet: str,
) -> bool:
    """
    Recheck monitoring authorization.

    Prevent processing a wallet whose
    authorization has been removed.
    """

    with factory() as session:
        result = session.execute(
            select(TraderWatchlist.id)
            .where(
                TraderWatchlist.owner_id == owner
            )
            .where(
                TraderWatchlist.wallet_address == wallet
            )
            .where(
                TraderWatchlist.status == "ACTIVE"
            )
            .where(
                TraderWatchlist.slot_number.is_not(None)
            )
        ).first()

    return result is not None


def observe_one(
    factory,
    owner: str,
    wallet: str,
) -> dict:
    """
    Fetch and persist one account snapshot.

    Failed Hyperliquid reads never replace
    the existing position baseline.

    The snapshot and generated events are
    committed atomically.
    """

    snapshot = fetch_account_snapshot(wallet)

    if not still_active(
        factory,
        owner,
        wallet,
    ):
        return {
            "observation_status": (
                "SKIPPED_NOT_AUTHORIZED"
            )
        }

    with factory.begin() as session:
        session.execute(
            text(
                "SELECT pg_advisory_xact_lock("
                "hashtext(:namespace), "
                "hashtext(:owner))"
            ),
            {
                "namespace": "fomocopy_watchlist_v1",
                "owner": owner,
            },
        )

        authorized = session.execute(
            select(TraderWatchlist.id)
            .where(
                TraderWatchlist.owner_id == owner
            )
            .where(
                TraderWatchlist.wallet_address == wallet
            )
            .where(
                TraderWatchlist.status == "ACTIVE"
            )
            .where(
                TraderWatchlist.slot_number.is_not(None)
            )
        ).first()

        if authorized is None:
            return {
                "observation_status": (
                    "SKIPPED_NOT_AUTHORIZED"
                )
            }

        return process_account_snapshot(
            session,
            snapshot,
        )


def check_lock(
    connection,
    backend_pid: int,
) -> None:
    """
    Verify that the authoritative PostgreSQL
    connection has not been replaced.
    """

    current_pid = connection.execute(
        text("SELECT pg_backend_pid()")
    ).scalar_one()

    connection.commit()

    if current_pid != backend_pid:
        raise RuntimeError(
            "Position worker lost advisory-lock connection"
        )


def run() -> None:
    """
    Main monitoring loop.

    Run as an independent Railway worker.

    Do not start inside FastAPI.
    """

    logging.basicConfig(
        level=logging.INFO,
        format=(
            "%(asctime)s %(levelname)s %(message)s"
        ),
    )

    signal.signal(
        signal.SIGTERM,
        request_stop,
    )

    signal.signal(
        signal.SIGINT,
        request_stop,
    )

    settings = get_settings()

    engine = create_engine_from_settings(
        settings
    )

    factory = create_session_factory(
        engine
    )

    lock_connection = None

    try:
        lock_connection = engine.connect()

        backend_pid = lock_connection.execute(
            text("SELECT pg_backend_pid()")
        ).scalar_one()

        acquired = lock_connection.execute(
            text(
                "SELECT pg_try_advisory_lock(:key)"
            ),
            {
                "key": LOCK_KEY,
            },
        ).scalar_one()

        lock_connection.commit()

        if not acquired:
            raise RuntimeError(
                "Another position worker owns "
                "the monitoring lock"
            )

        LOG.info(
            "Position observer started instance=%s",
            INSTANCE_ID,
        )

        while not STOP:
            check_lock(
                lock_connection,
                backend_pid,
            )

            try:
                wallets = active_wallets(
                    factory
                )

            except Exception:
                LOG.exception(
                    "Watchlist read failed; "
                    "no positions processed"
                )

                wallets = []

            for owner, wallet in wallets:
                if STOP:
                    break

                try:
                    result = observe_one(
                        factory,
                        owner,
                        wallet,
                    )

                    LOG.info(
                        "Snapshot processed "
                        "wallet_suffix=%s result=%s",
                        wallet[-6:],
                        result,
                    )

                except Exception:
                    LOG.exception(
                        "Position observation failed "
                        "wallet_suffix=%s",
                        wallet[-6:],
                    )

            deadline = (
                time.monotonic()
                + POLL_SECONDS
            )

            while (
                not STOP
                and time.monotonic() < deadline
            ):
                remaining = max(
                    0,
                    deadline - time.monotonic(),
                )

                time.sleep(
                    min(0.5, remaining)
                )

    finally:
        if lock_connection is not None:
            lock_connection.close()

        engine.dispose()

        LOG.info(
            "Position observer stopped"
        )


if __name__ == "__main__":
    run()
