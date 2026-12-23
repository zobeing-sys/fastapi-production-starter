"""Shadow decision consumer. DEVELOPMENT AND SYNTHETIC TESTING ONLY.

It refuses to start unless SHADOW_DECISION_ENGINE_ENABLED is true. In
production it also needs SHADOW_PRODUCTION_APPROVED=true, the owner's
explicit approval (Prompt 4 lot 5). One process at a time owns the advisory lock.

    python -m app.workers.shadow_decision_worker --once
    python -m app.workers.shadow_decision_worker

Each pass decides new source events, then checks, revalidates or expires the
active Pending Entries (60-second timer, batch B3).

It writes Shadow decisions. When TESTNET_MIRROR_ENABLED is true (and every
Testnet order gate is open), each pass then mirrors the new Shadow fills as
Testnet orders (lot 5a, ``app.execution.testnet_mirror``), after checking the
Testnet account against its ledger once a minute (``testnet_safety``).
Never Mainnet.
"""

from __future__ import annotations

import logging
import signal
import sys
import threading
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import Settings, get_settings
from app.core.reference_clock import calibrate
from app.db.session import create_engine_from_settings
from app.decision.capital import CapitalConfigInput
from app.decision.capital_store import (
    current_capital_configuration,
    insert_capital_configuration,
)
from app.decision.pending import process_pending
from app.decision.pipeline import PassResult, run_pass
from app.execution import testnet_mirror, testnet_safety
from app.services.audit_journal import record_audit
from app.services.market_snapshot import fetch_market_snapshot
from app.services.rate_limit_priority import configure_rate_limit_store
from app.services.shadow_traders import follow_owner_for

LOG = logging.getLogger("fomocopy.shadow_decision_worker")
LOCK_KEY = 74021030  # unique: see test_advisory_lock_keys_are_unique
POLL_SECONDS = 2


class ConsumerRefused(RuntimeError):
    """The consumer is disabled, or another one is running."""


SHADOW_CAPITAL_BOOTSTRAPPED = "SHADOW_CAPITAL_BOOTSTRAPPED"


def bootstrap_capital(engine, settings: Settings) -> bool:
    """Record SHADOW_BOOTSTRAP_CAPITAL once, if the owner has no capital yet.

    Uses the capital policy (an unapproved amount is refused) and writes an
    audit record. Never changes an existing configuration.
    """
    amount = settings.shadow_bootstrap_capital.strip()
    owner = settings.shadow_primary_owner_id
    if not amount or not owner:
        return False
    with engine.begin() as connection:
        if current_capital_configuration(connection, owner) is not None:
            return False
        config_id, snapshot = insert_capital_configuration(
            connection, owner,
            CapitalConfigInput(authorized_trading_capital=Decimal(amount)),
            actor="operator:SHADOW_BOOTSTRAP_CAPITAL")
        record_audit(
            connection, action=SHADOW_CAPITAL_BOOTSTRAPPED,
            target=f"capital_configuration:{config_id}",
            after={"authorized_trading_capital": str(amount),
                   "base_unit": str(snapshot.base_unit),
                   "execution_mode": "SHADOW"})
    LOG.info("Shadow capital recorded from SHADOW_BOOTSTRAP_CAPITAL: %s", amount)
    return True


def run_once(
    engine, settings: Settings, *, market_provider=fetch_market_snapshot
) -> PassResult | None:
    owner = settings.shadow_primary_owner_id
    follow_owner = follow_owner_for(owner, owner)
    with engine.connect() as connection:
        if current_capital_configuration(connection, owner) is None:
            return None  # nothing can be sized; the caller logs it once
    result = run_pass(
        engine,
        owner_id=owner,
        follow_owner=follow_owner,
        market_provider=market_provider,
    )
    # After the decisions, so exits and closes are recorded first.
    pending = process_pending(
        engine,
        owner_id=owner,
        follow_owner=follow_owner,
        market_provider=market_provider,
    )
    if pending.executed or pending.canceled or pending.expired or pending.failed:
        LOG.info(
            "Pending entries executed=%d canceled=%d expired=%d failed=%d",
            pending.executed,
            pending.canceled,
            pending.expired,
            len(pending.failed),
        )
    try:
        mirror_testnet(engine, owner)
    except Exception:  # noqa: BLE001
        # Testnet is a mirror: its failure must never stop Shadow capture.
        # The next pass retries; entries stay gated on a current MATCH.
        LOG.exception("Testnet mirror pass failed; Shadow continues")
    return result


def mirror_testnet(engine, owner: str, *, environ=None, clock=None,
                   info_transport=None, exchange_transport=None,
                   trader_info=None, health_provider=None):
    """Mirror new Shadow fills on Testnet; off unless its flag is true."""
    if not testnet_mirror.mirror_flag_enabled(environ):
        return None
    now = clock or (lambda: datetime.now(UTC))
    reconcile_testnet(engine, owner, now(), transport=info_transport)
    mirrored = testnet_mirror.mirror_pass(
        engine, owner_id=owner, clock=now, environ=environ,
        info_transport=info_transport, exchange_transport=exchange_transport,
        trader_info=trader_info, health_provider=health_provider)
    if mirrored.submitted or mirrored.skipped or mirrored.refused:
        LOG.info("Testnet mirror submitted=%d skipped=%d refused=%d",
                 mirrored.submitted, mirrored.skipped, mirrored.refused)
    if mirrored.stopped_reason:
        LOG.warning("Testnet mirror paused: %s", mirrored.stopped_reason)
    return mirrored


def reconcile_testnet(engine, owner: str, now: datetime, *, transport=None):
    """Check the Testnet account against the ledger, at most once a minute."""
    with engine.connect() as connection:
        account = testnet_mirror.testnet_account(connection, owner)
        if account is None or not testnet_safety.reconcile_due(
                connection, account, now):
            return None
    result = testnet_safety.reconcile(engine, account, now=now,
                                      transport=transport)
    if result.status != "MATCH":
        LOG.warning("Testnet reconciliation %s: %s", result.status,
                    result.reason)
    return result


def consume(engine, settings: Settings, stop: threading.Event, *, once=False) -> None:
    if not settings.shadow_decision_engine_enabled:
        raise ConsumerRefused("SHADOW_DECISION_ENGINE_ENABLED is not true")
    if settings.environment == "production" and not \
            settings.shadow_production_approved:  # settings refuse this already
        raise ConsumerRefused("The Shadow decision engine is not approved")
    with engine.connect() as lock:
        if not lock.execute(
            text("SELECT pg_try_advisory_lock(:key)"), {"key": LOCK_KEY}
        ).scalar_one():
            raise ConsumerRefused("Another Shadow decision consumer is running")
        lock.commit()
        LOG.info("Shadow decision engine started (Testnet mirror %s)",
                 "ON" if testnet_mirror.mirror_flag_enabled() else "off")
        warned = False
        try:
            while not stop.is_set():
                # Raises when the connection, and with it the lock, is gone.
                lock.execute(text("SELECT 1"))
                lock.commit()
                result = run_once(engine, settings)
                if result is None:
                    if not warned:
                        LOG.warning("No Shadow capital configuration for the "
                                    "owner: the engine waits")
                        warned = True
                elif result.decided or result.failed:
                    LOG.info(
                        "Shadow pass decided=%d accepted=%d rejected=%d failed=%d",
                        result.decided,
                        result.accepted,
                        result.rejected,
                        len(result.failed),
                    )
                if once:
                    return
                stop.wait(POLL_SECONDS)
        finally:
            try:
                # Explicit, so an immediate restart finds the lock free.
                lock.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": LOCK_KEY})
                lock.commit()
            except SQLAlchemyError:
                lock.invalidate()  # a dead session has released it already


def main() -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    stop = threading.Event()
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, lambda *_: stop.set())
    settings = get_settings()
    engine = create_engine_from_settings(settings)
    try:
        configure_rate_limit_store(engine, producer="shadow-decision")
        calibrate(engine)
        bootstrap_capital(engine, settings)
        consume(engine, settings, stop, once="--once" in sys.argv[1:])
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
