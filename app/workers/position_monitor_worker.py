"""
FomoCopy V1 - Day-1 Position Monitoring Worker.

PUBLIC POSITION OBSERVATION ONLY. No signing, orders, or funds movement.

A wallet is observed only while ALL of these hold in PostgreSQL:
- status is ACTIVE
- a monitoring slot is reserved
- durable explicit owner consent exists and has not been revoked

This worker is also the authoritative activator: an owner-requested
SUBSCRIBING wallet becomes ACTIVE only after a successful public observation,
under the worker's verified advisory lock, with consent rechecked inside the
activating transaction. The API can never set ACTIVE.

It is also the authoritative release confirmer: an owner revocation moves a
wallet to RELEASING (consent revoked, slot still held). Each loop, before any
activation or observation, the worker confirms RELEASING -> RELEASED under
the same owner advisory lock and a row lock, only while consent is revoked
and its own advisory lock is verifiably held. Release never fetches
Hyperliquid and never restores consent; re-monitoring after RELEASED needs a
new explicit signed owner consent.

Row hygiene: a malformed row (bad owner or wallet), a wallet held by more
than one owner, or more than MAX_WALLETS distinct authorized wallets never
crashes the worker loop. Malformed rows are skipped; a duplicated wallet is
observed once (deterministically, under its earliest authorized owner); and
wallets beyond capacity are not observed. Every such anomaly is logged at
ERROR/WARNING and surfaced through Global Health as REQUIRES_REVIEW. No row
state is ever changed by this hygiene, so nothing is silently evicted.

FOLLOW != MONITORING. MONITORING != TRADING.
"""

from __future__ import annotations

import json
import logging
import signal
import socket
import sys
import threading
import time
from datetime import datetime
from uuid import uuid4

from sqlalchemy import func, or_, select, text, update

from app.core.config import get_settings
from app.core.reference_clock import (
    calibrate,
    db_now,
    local_clock_evidence,
    reference_now,
)
from app.db.session import create_engine_from_settings, create_session_factory
from app.models.trader_watchlist import MAX_ACTIVE_WALLETS, TraderWatchlist
from app.services.asset_risk_health import (
    register_observed_position_assets,
    run_asset_risk_check,
)
from app.services.backfill_retry import (
    backfill_due,
    backfill_retry_state,
    clear_backfill_retry,
    record_backfill_failure,
    record_recovery_gap,
    retry_after_from,
)
from app.services.clock_health import run_clock_check, sync_local_clock_drift
from app.services.critical_evidence import (
    load_thresholds,
    record_reconciliation,
    record_source_failure,
    record_source_observation,
)
from app.services.hyperliquid_account_state import fetch_account_snapshot
from app.services.hyperliquid_historical_fills import fetch_user_fills
from app.services.position_reconciliation import (
    ReconciliationUnavailable,
    reconcile_after_gap,
    reconciliation_plan,
    record_continuous_reconciliation,
)
from app.services.position_snapshot_processor import (
    get_candidate,
    process_account_snapshot,
    snapshot_state_hash,
    validate_snapshot,
)
from app.services.rate_limit_priority import (
    CLOCK_HEALTH,
    CURRENT_STATE_CONFIRMATION,
    HYPERLIQUID_INFO,
    RECONCILIATION,
    SOURCE_MONITORING,
    WATCHLIST_SUBSCRIPTION,
    DurableRateLimiter,
    configure_rate_limit_store,
    declared_hyperliquid_budget,
    persist_rate_limit_status,
    request_priority,
)
from app.services.signal_state import (
    NEEDS_RECOVERY_STATES,
    SOURCE_USER_FEED,
    evaluate_and_persist_signal_states,
    stored_signal_state,
)
from app.services.trader_watchlist_service import (
    WatchlistInvalidInput,
    confirm_release,
    normalize_owner,
    normalize_wallet,
    transition_monitoring,
)

LOG = logging.getLogger("fomocopy.position_worker")

LOCK_KEY = 74021002
WORKER_ID = "position-monitor-primary"
ROLE = "position_monitor"
INSTANCE_ID = f"{socket.gethostname()}-{uuid4().hex[:12]}"
POLL_SECONDS = 10
HEARTBEAT_SECONDS = 5
MAX_WALLETS = MAX_ACTIVE_WALLETS
STOP = False
LOCK_LOST = threading.Event()
# Why the heartbeat thread set LOCK_LOST (database failure or lost lock).
LOCK_LOST_REASON: str | None = None

# Process exit codes. Intentional shutdown (SIGTERM/SIGINT) exits 0; any
# unexpected end of monitoring (database failure, lost advisory lock,
# supervision failure) exits non-zero so a platform restart policy of
# "On Failure" or "Always" restarts the worker, which must then re-acquire
# the advisory lock and reconcile before it observes again.
EXIT_OK = 0
EXIT_FAILURE = 1


def utc_now() -> datetime:
    """Internal "now": PostgreSQL reference time (see app.core.reference_clock)."""
    return reference_now()


def request_stop(_signum: int, _frame: object) -> None:
    global STOP
    STOP = True


def monitoring_authorized_clauses(status: str = "ACTIVE") -> tuple:
    """SQL predicates that must all hold before any observation step.

    Consent is never inferred from ACTIVE or a reserved slot: the durable
    explicit consent columns are checked on every authorization read.
    ``status`` is ACTIVE for observation and SUBSCRIBING for activation.
    """
    return (
        TraderWatchlist.status == status,
        TraderWatchlist.slot_number.is_not(None),
        TraderWatchlist.monitoring_authorized.is_(True),
        TraderWatchlist.consent_granted_at.is_not(None),
        TraderWatchlist.consent_revoked_at.is_(None),
    )


def _clean_rows(rows, context: str) -> list[tuple[str, str]]:
    """Normalize (owner, wallet) rows, skipping malformed ones loudly.

    One bad row must never take down the whole monitoring loop.
    """
    cleaned: list[tuple[str, str]] = []
    for owner, wallet in rows:
        try:
            cleaned.append((normalize_owner(owner), normalize_wallet(wallet)))
        except (WatchlistInvalidInput, AttributeError, TypeError):
            LOG.error(
                "Skipping malformed watchlist row context=%s owner_present=%s",
                context,
                bool(owner),
            )
    return cleaned


def monitoring_selection(factory) -> dict:
    """Select explicitly authorized wallets to observe, with anomaly evidence.

    Rows are ordered deterministically (earliest activation first), so the
    same wallets are chosen on every loop. At most MAX_WALLETS distinct
    wallets are selected; each wallet is selected once.
    """
    with factory() as session:
        rows = session.execute(
            select(TraderWatchlist.owner_id, TraderWatchlist.wallet_address)
            .where(*monitoring_authorized_clauses())
            .order_by(
                TraderWatchlist.activated_at.asc().nulls_last(),
                TraderWatchlist.requested_at.asc().nulls_last(),
                TraderWatchlist.owner_id,
                TraderWatchlist.slot_number,
                TraderWatchlist.id,
            )
        ).all()
    cleaned = _clean_rows(rows, "observation")
    selected: dict[str, str] = {}
    duplicates: list[tuple[str, str]] = []
    over_capacity: list[tuple[str, str]] = []
    for owner, wallet in cleaned:
        if wallet in selected:
            if selected[wallet] != owner:
                duplicates.append((owner, wallet))
            continue
        if len(selected) >= MAX_WALLETS:
            over_capacity.append((owner, wallet))
            continue
        selected[wallet] = owner
    return {
        "selected": sorted((owner, wallet) for wallet, owner in selected.items()),
        "malformed": len(rows) - len(cleaned),
        "duplicates": duplicates,
        "over_capacity": over_capacity,
    }


def active_wallets(factory) -> list[tuple[str, str]]:
    """Select only explicitly authorized monitoring wallets.

    Never raises on bad data: anomalies are logged and skipped.
    """
    selection = monitoring_selection(factory)
    if selection["duplicates"]:
        LOG.warning(
            "Wallet authorized for multiple owners; observed once "
            "wallet_suffixes=%s",
            sorted({wallet[-6:] for _, wallet in selection["duplicates"]}),
        )
    if selection["over_capacity"]:
        LOG.error(
            "Global monitoring capacity exceeded; %d wallet(s) not observed "
            "and left unchanged for review wallet_suffixes=%s",
            len(selection["over_capacity"]),
            [wallet[-6:] for _, wallet in selection["over_capacity"]],
        )
    return selection["selected"]


def still_active(factory, owner: str, wallet: str) -> bool:
    """Check whether monitoring remains authorized, including consent."""
    with factory() as session:
        result = session.execute(
            select(TraderWatchlist.id)
            .where(TraderWatchlist.owner_id == owner)
            .where(TraderWatchlist.wallet_address == wallet)
            .where(*monitoring_authorized_clauses())
        ).first()
    return result is not None


def _record_source_failure_safely(factory, wallet: str, exc: Exception) -> None:
    """Persist a failed observation attempt without masking the error."""
    try:
        with factory.begin() as session:
            record_source_failure(
                session,
                wallet=wallet,
                reason=f"{type(exc).__name__}: {exc}",
            )
    except Exception:
        LOG.exception(
            "Could not persist source-state failure wallet_suffix=%s",
            wallet[-6:],
        )


def _record_reconciliation_unavailable(
    session, snapshot, candidate, plan: dict, reason: str
) -> dict:
    """Fresh source state, but missed transitions could not be verified.

    The baseline is NOT advanced: it stays at the durable checkpoint so the
    next loop retries the backfill over the full gap. No diff events are
    emitted, so missed OPEN / INCREASE are never replayed as live.
    """
    validated = validate_snapshot(snapshot)
    record_source_observation(
        session,
        wallet=validated["wallet"],
        trader_candidate_id=candidate.id if candidate is not None else None,
        observed_at=validated["observed_at"],
        source_time=validated["source_at"],
        observation_status="RECONCILIATION_UNAVAILABLE",
        state_hash=snapshot_state_hash(snapshot),
        persisted=False,
    )
    record_reconciliation(
        session,
        wallet=validated["wallet"],
        status="UNAVAILABLE",
        method="FILL_BACKFILL",
        detail={"reason": reason[:300], "gap_seconds": plan.get("gap_seconds")},
    )
    return {
        "observation_status": "RECONCILIATION_UNAVAILABLE",
        "initialized": False,
        "events_created": 0,
        "reconciliation_status": "UNAVAILABLE",
    }


def snapshot_work_class(factory, wallet: str) -> str:
    """Rate-limit class of a wallet snapshot.

    While the wallet's signal is lost or recovering, its snapshot is
    current-state confirmation for recovery (P0); otherwise it is routine
    source monitoring (P1). Unknown state falls back to P1.
    """
    try:
        with factory() as session:
            state = stored_signal_state(session, SOURCE_USER_FEED, wallet.lower())
    except Exception:
        return SOURCE_MONITORING
    if state in NEEDS_RECOVERY_STATES:
        return CURRENT_STATE_CONFIRMATION
    return SOURCE_MONITORING


def observe_one(
    factory,
    owner: str,
    wallet: str,
    *,
    fills_reader=fetch_user_fills,
    thresholds=None,
) -> dict:
    """Fetch and process a public account snapshot under authorization.

    Authorization (ACTIVE + slot + unrevoked consent) is checked before the
    fetch, again after the fetch, and finally under the owner advisory lock
    with a row lock immediately before persistence. Revocation takes the
    same owner advisory lock, so it cannot commit between the final check
    and the snapshot write.

    Every attempt produces per-wallet source-state evidence, and every
    accepted observation is reconciled against current Hyperliquid state
    (continuous snapshot diff, or a fill backfill after a gap). Network
    reads (snapshot, fills) happen before any lock is taken.
    """
    thresholds = thresholds or load_thresholds()
    if LOCK_LOST.is_set():
        raise RuntimeError(
            "Position worker no longer has authoritative lock evidence"
        )
    if not still_active(factory, owner, wallet):
        return {
            "observation_status": "SKIPPED_NOT_AUTHORIZED",
            "authorization_stage": "before_fetch",
        }
    work_class = snapshot_work_class(factory, wallet)
    try:
        with request_priority(work_class):
            snapshot = fetch_account_snapshot(wallet)
        validate_snapshot(snapshot)
    except Exception as exc:
        _record_source_failure_safely(factory, wallet, exc)
        raise
    if LOCK_LOST.is_set():
        raise RuntimeError(
            "Position worker lost authoritative lock during fetch"
        )
    if not still_active(factory, owner, wallet):
        return {
            "observation_status": "SKIPPED_NOT_AUTHORIZED",
            "authorization_stage": "after_fetch",
        }
    with factory() as session:
        plan = reconciliation_plan(session, snapshot, thresholds)
    fills = None
    fills_error = None
    fills_exc = None
    backing_off = False
    if plan["required"]:
        # Bounded exponential backoff: a failed backfill is never retried
        # on the next cycle. No network request while backing off.
        with factory() as session:
            retry = backfill_retry_state(session, wallet)
        if not backfill_due(retry):
            backing_off = True
            fills_error = (
                "backfill_backoff_until "
                f"{retry['next_attempt_at'].isoformat()} "
                f"after {retry['failures']} failure(s)"
            )
        else:
            try:
                with request_priority(RECONCILIATION):
                    fills = fills_reader(wallet, plan["start_ms"], plan["end_ms"])
            except Exception as exc:
                fills_exc = exc
                fills_error = f"{type(exc).__name__}: {exc}"
                LOG.warning(
                    "Fill backfill unavailable wallet_suffix=%s error=%s",
                    wallet[-6:],
                    type(exc).__name__,
                )
    with factory.begin() as session:
        session.execute(
            text(
                "SELECT pg_advisory_xact_lock("
                "hashtext(:namespace), hashtext(:owner))"
            ),
            {"namespace": "fomocopy_watchlist_v1", "owner": owner},
        )
        authorized = session.execute(
            select(TraderWatchlist.id)
            .where(TraderWatchlist.owner_id == owner)
            .where(TraderWatchlist.wallet_address == wallet)
            .where(*monitoring_authorized_clauses())
            .with_for_update()
        ).first()
        if authorized is None:
            return {
                "observation_status": "SKIPPED_NOT_AUTHORIZED",
                "authorization_stage": "before_persistence",
            }
        if LOCK_LOST.is_set():
            raise RuntimeError(
                "Position worker lost authoritative lock before persistence"
            )
        validated = validate_snapshot(snapshot)
        candidate = get_candidate(session, validated["wallet"])
        if plan["required"]:
            # Durable outage evidence for every gap-triggered recovery,
            # written with the backfill outcome (success or failure).
            record_recovery_gap(
                session, wallet, gap_started_at=plan["checkpoint_from"]
            )
            if fills_error is not None:
                next_attempt = None
                if not backing_off:
                    next_attempt = record_backfill_failure(
                        session, wallet, error=fills_error,
                        retry_after_seconds=retry_after_from(fills_exc),
                    )
                outcome = _record_reconciliation_unavailable(
                    session, snapshot, candidate, plan, fills_error
                )
                outcome["backfill_backing_off"] = backing_off
                if next_attempt is not None:
                    outcome["backfill_next_attempt_at"] = next_attempt.isoformat()
                return outcome
            try:
                with session.begin_nested():
                    result = reconcile_after_gap(session, snapshot, plan, fills)
            except ReconciliationUnavailable as exc:
                next_attempt = record_backfill_failure(
                    session, wallet, error=f"ReconciliationUnavailable: {exc}",
                )
                outcome = _record_reconciliation_unavailable(
                    session, snapshot, candidate, plan, str(exc)
                )
                outcome["backfill_next_attempt_at"] = next_attempt.isoformat()
                return outcome
            clear_backfill_retry(session, wallet)
        else:
            clear_backfill_retry(session, wallet)
            result = process_account_snapshot(session, snapshot)
            if result.get("observation_status") != "REJECTED_STALE":
                record_continuous_reconciliation(
                    session,
                    wallet=validated["wallet"],
                    method=plan["method"] or "CONTINUOUS_SNAPSHOT",
                    snapshot=snapshot,
                    result=result,
                )
        status = result.get("observation_status") or "OBSERVED"
        accepted = status != "REJECTED_STALE"
        record_source_observation(
            session,
            wallet=validated["wallet"],
            trader_candidate_id=candidate.id if candidate is not None else None,
            observed_at=validated["observed_at"],
            source_time=validated["source_at"],
            observation_status=status,
            state_hash=snapshot_state_hash(snapshot),
            persisted=accepted,
        )
        if accepted:
            # Per-wallet freshness evidence for real_time_monitored. Only a
            # successful, persisted observation refreshes it.
            session.execute(
                update(TraderWatchlist)
                .where(TraderWatchlist.id == authorized.id)
                .values(last_heartbeat_at=utc_now())
            )
            # Observed assets enter the registry as RISK_UNKNOWN; each in its
            # own savepoint so a bad symbol never rolls back observation.
            registration = register_observed_position_assets(
                session, [position.asset for position in snapshot.positions]
            )
            if registration["unregistrable"]:
                LOG.warning(
                    "Observed assets not registrable wallet_suffix=%s count=%d",
                    wallet[-6:],
                    len(registration["unregistrable"]),
                )
        return result


def run_evidence_producers(
    engine,
    factory,
    *,
    thresholds,
    schedule: dict,
    now: float | None = None,
) -> dict:
    """Run evidence producers. Never raises.

    Every loop: signal-state evaluation (and the limiter's recovery flag)
    and the rate-limit evidence snapshot. When due: clock and asset risk.
    """
    current = time.monotonic() if now is None else now
    outcome: dict = {}
    try:
        with engine.begin() as connection:
            signals = evaluate_and_persist_signal_states(
                connection, thresholds=thresholds
            )
        DurableRateLimiter(
            engine, HYPERLIQUID_INFO, declared_hyperliquid_budget(),
            producer=WORKER_ID,
        ).set_recovery_active(signals["recovery_active"])
        outcome["signal_states"] = {
            "subjects": signals["subjects"],
            "transitions": signals["transitions"],
            "recovery_active": signals["recovery_active"],
        }
    except Exception:
        LOG.exception("Signal state evaluation failed")
    try:
        with engine.begin() as connection:
            outcome["rate_limit"] = persist_rate_limit_status(
                connection, HYPERLIQUID_INFO, producer=WORKER_ID
            )
    except Exception:
        LOG.exception("Rate limit evidence producer failed")
    if current >= schedule.get("clock", 0):
        try:
            with request_priority(CLOCK_HEALTH):
                outcome["clock"] = run_clock_check(engine, thresholds=thresholds)
        except Exception:
            LOG.exception("Clock evidence producer failed")
        schedule["clock"] = current + thresholds.clock_check_interval_seconds
    if current >= schedule.get("asset_risk", 0):
        try:
            outcome["asset_risk"] = run_asset_risk_check(factory)
        except Exception:
            LOG.exception("Asset risk evidence producer failed")
        schedule["asset_risk"] = (
            current + thresholds.asset_risk_check_interval_seconds
        )
    return outcome


def pending_activations(factory) -> list[tuple[str, str]]:
    """Owner-requested SUBSCRIBING wallets with consent and a reserved slot."""
    with factory() as session:
        rows = session.execute(
            select(TraderWatchlist.owner_id, TraderWatchlist.wallet_address)
            .where(*monitoring_authorized_clauses("SUBSCRIBING"))
            .order_by(
                TraderWatchlist.requested_at,
                TraderWatchlist.owner_id,
                TraderWatchlist.slot_number,
            )
        ).all()
    return _clean_rows(rows, "activation")


def _pending_activation_exists(factory, owner: str, wallet: str) -> bool:
    with factory() as session:
        return session.execute(
            select(TraderWatchlist.id)
            .where(TraderWatchlist.owner_id == owner)
            .where(TraderWatchlist.wallet_address == wallet)
            .where(*monitoring_authorized_clauses("SUBSCRIBING"))
        ).first() is not None


def _skipped_activation(reason: str, stage: str) -> dict:
    return {
        "activation_status": reason,
        "authorization_stage": stage,
    }


def activate_one(
    factory,
    owner: str,
    wallet: str,
    *,
    lock_backend_pid: int,
) -> dict:
    """Authoritatively move one SUBSCRIBING wallet to ACTIVE.

    ACTIVE is set only when ALL hold:
    - explicit unrevoked consent and a reserved slot (checked before the
      fetch and again under row + owner advisory locks in the activating
      transaction, so a concurrent revocation always wins);
    - a successful, validated public Hyperliquid observation of this wallet
      (any fetch/validation failure propagates and leaves SUBSCRIBING);
    - this worker's PostgreSQL advisory lock is verifiably held, both via
      the heartbeat evidence flag and pg_locks inside the transaction;
    - global capacity and one-owner-per-wallet invariants still hold.

    The activation observation is not persisted; snapshots are persisted
    only by the ACTIVE observation pipeline (observe_one).
    """
    if LOCK_LOST.is_set():
        raise RuntimeError(
            "Position worker no longer has authoritative lock evidence"
        )
    if not _pending_activation_exists(factory, owner, wallet):
        return _skipped_activation("SKIPPED_NOT_AUTHORIZED", "before_fetch")

    with request_priority(WATCHLIST_SUBSCRIPTION):
        snapshot = fetch_account_snapshot(wallet)
    validated = validate_snapshot(snapshot)
    if validated["wallet"] != wallet.lower():
        raise RuntimeError("Hyperliquid snapshot wallet mismatch")

    if LOCK_LOST.is_set():
        raise RuntimeError(
            "Position worker lost authoritative lock during activation fetch"
        )

    with factory.begin() as session:
        session.execute(
            text(
                "SELECT pg_advisory_xact_lock("
                "hashtext(:namespace), hashtext(:owner))"
            ),
            {"namespace": "fomocopy_watchlist_v1", "owner": owner},
        )
        pending = session.execute(
            select(TraderWatchlist.id)
            .where(TraderWatchlist.owner_id == owner)
            .where(TraderWatchlist.wallet_address == wallet)
            .where(*monitoring_authorized_clauses("SUBSCRIBING"))
            .with_for_update()
        ).first()
        if pending is None:
            return _skipped_activation(
                "SKIPPED_NOT_AUTHORIZED",
                "before_activation",
            )

        if LOCK_LOST.is_set() or not advisory_lock_is_held(
            session.connection(),
            lock_backend_pid,
            LOCK_KEY,
        ):
            raise RuntimeError(
                "Position worker advisory lock not held at activation"
            )

        active_count = session.scalar(
            select(
                func.count(func.distinct(func.lower(TraderWatchlist.wallet_address)))
            )
            .where(*monitoring_authorized_clauses())
            .where(func.lower(TraderWatchlist.wallet_address) != wallet)
        )
        if active_count >= MAX_WALLETS:
            return _skipped_activation("CAPACITY_EXHAUSTED", "before_activation")

        other_owner = session.execute(
            select(TraderWatchlist.id)
            .where(TraderWatchlist.wallet_address == wallet)
            .where(TraderWatchlist.owner_id != owner)
            .where(*monitoring_authorized_clauses())
        ).first()
        if other_owner is not None:
            return _skipped_activation(
                "WALLET_ACTIVE_FOR_OTHER_OWNER",
                "before_activation",
            )

        result = transition_monitoring(
            session,
            owner_id=owner,
            wallet=wallet,
            new_status="ACTIVE",
        )
        return {
            "activation_status": "ACTIVATED",
            "status": result["entry"]["status"],
            "trading": "disabled",
        }


def consent_inactive_clause():
    """Consent is revoked or was never authorized (never inferred active)."""
    return or_(
        TraderWatchlist.monitoring_authorized.is_(False),
        TraderWatchlist.consent_revoked_at.is_not(None),
    )


def releasable_clauses() -> tuple:
    """SQL predicates that must all hold before confirming a release."""
    return (
        TraderWatchlist.status == "RELEASING",
        TraderWatchlist.slot_number.is_not(None),
        consent_inactive_clause(),
    )


def pending_releases(factory) -> list[tuple[str, str]]:
    """RELEASING wallets whose consent is revoked and slot still held."""
    with factory() as session:
        rows = session.execute(
            select(TraderWatchlist.owner_id, TraderWatchlist.wallet_address)
            .where(*releasable_clauses())
            .order_by(
                TraderWatchlist.last_state_change_at,
                TraderWatchlist.owner_id,
                TraderWatchlist.slot_number,
            )
        ).all()
    return _clean_rows(rows, "release")


def release_one(
    factory,
    owner: str,
    wallet: str,
    *,
    lock_backend_pid: int,
) -> dict:
    """Authoritatively confirm RELEASING -> RELEASED for one wallet.

    RELEASED is set only when ALL hold, inside one transaction:
    - the owner advisory xact lock is held (the same lock revocation and
      observation persistence take, so an in-flight observation finishes
      first and none can persist afterwards);
    - the row is locked FOR UPDATE and is still RELEASING with a slot held;
    - consent is revoked (or was never authorized);
    - this worker's PostgreSQL advisory lock is verifiably held.

    No Hyperliquid fetch happens here, and consent fields are never written:
    confirm_release only clears the slot and stamps released_at.
    """
    if LOCK_LOST.is_set():
        raise RuntimeError(
            "Position worker no longer has authoritative lock evidence"
        )
    with factory.begin() as session:
        session.execute(
            text(
                "SELECT pg_advisory_xact_lock("
                "hashtext(:namespace), hashtext(:owner))"
            ),
            {"namespace": "fomocopy_watchlist_v1", "owner": owner},
        )
        releasable = session.execute(
            select(TraderWatchlist.id)
            .where(TraderWatchlist.owner_id == owner)
            .where(TraderWatchlist.wallet_address == wallet)
            .where(*releasable_clauses())
            .with_for_update()
        ).first()
        if releasable is None:
            return {
                "release_status": "SKIPPED_NOT_RELEASABLE",
                "authorization_stage": "before_release",
            }
        # pg_locks evidence first, then the heartbeat flag as the very last
        # check before the state change.
        if not advisory_lock_is_held(
            session.connection(),
            lock_backend_pid,
            LOCK_KEY,
        ) or LOCK_LOST.is_set():
            raise RuntimeError(
                "Position worker advisory lock not held at release"
            )
        result = confirm_release(session, owner_id=owner, wallet=wallet)
        return {
            "release_status": "RELEASED",
            "status": result["entry"]["status"],
            "trading": "disabled",
        }


def check_lock(connection, backend_pid: int) -> None:
    """Verify advisory-lock connection identity and keep it alive."""
    current_pid = connection.execute(
        text("SELECT pg_backend_pid()")
    ).scalar_one()
    connection.commit()
    if current_pid != backend_pid:
        raise RuntimeError("Position worker lost advisory-lock connection")


def advisory_lock_is_held(connection, backend_pid: int, lock_key: int) -> bool:
    """Check granted PostgreSQL advisory-lock evidence for one backend."""
    held = connection.execute(
        text("""
            SELECT EXISTS (
                SELECT 1
                FROM pg_locks
                WHERE locktype = 'advisory'
                  AND granted
                  AND pid = :pid
                  AND CAST(classid AS bigint) = (
                      (CAST(:key AS bigint) >> 32) & 4294967295
                  )
                  AND CAST(objid AS bigint) = (
                      CAST(:key AS bigint) & 4294967295
                  )
                  AND objsubid = 1
            )
        """),
        {"pid": backend_pid, "key": lock_key},
    ).scalar_one()
    return bool(held)


def _lock_is_held(engine, backend_pid: int) -> bool:
    """Read PostgreSQL lock-table evidence for the lock-owning backend."""
    with engine.connect() as connection:
        return advisory_lock_is_held(connection, backend_pid, LOCK_KEY)


def publish_heartbeat(
    engine,
    *,
    instance_id: str,
    started_at: datetime,
    backend_pid: int,
    status: str = "ACTIVE",
    last_error: str | None = None,
) -> bool:
    """Persist worker heartbeat and observed lock ownership independently."""
    lock_held = _lock_is_held(engine, backend_pid)
    effective_state = status if status != "ACTIVE" or lock_held else "STANDBY"
    with engine.begin() as connection:
        # The heartbeat is aged by other processes: stamp it with the
        # PostgreSQL reference clock, never this container's wall clock.
        stamp = db_now(connection)
        local_clock = local_clock_evidence()
        metadata = {
            "worker_identity": WORKER_ID,
            "role": ROLE,
            "instance_id": instance_id,
            "status": effective_state,
            "heartbeat_at": stamp.isoformat(),
            "started_at": started_at.isoformat(),
            "lock_key": LOCK_KEY,
            "lock_backend_pid": backend_pid,
            "lock_held": lock_held,
            "last_error": last_error[:500] if last_error else None,
            "local_clock": local_clock,
        }
        connection.execute(
            text("""
                INSERT INTO worker_registry
                    (id, role, instance_id, state, heartbeat_at, started_at, metadata)
                VALUES
                    (:id, :role, :instance, :state, :heartbeat, :started,
                     CAST(:metadata AS jsonb))
                ON CONFLICT (id) DO UPDATE SET
                    role = EXCLUDED.role,
                    instance_id = EXCLUDED.instance_id,
                    state = EXCLUDED.state,
                    heartbeat_at = EXCLUDED.heartbeat_at,
                    started_at = EXCLUDED.started_at,
                    metadata = EXCLUDED.metadata
            """),
            {
                "id": WORKER_ID,
                "role": ROLE,
                "instance": instance_id,
                "state": effective_state,
                "heartbeat": stamp,
                "started": started_at,
                "metadata": json.dumps(metadata),
            },
        )
        sync_local_clock_drift(
            connection, producer=WORKER_ID, evidence=local_clock, stamp=stamp
        )
    return lock_held


def _mark_lock_lost(reason: str) -> None:
    global LOCK_LOST_REASON
    if LOCK_LOST_REASON is None:
        LOCK_LOST_REASON = reason
    LOCK_LOST.set()


def _heartbeat_loop(
    engine,
    backend_pid: int,
    started_at: datetime,
    stop_event: threading.Event,
) -> None:
    """Own a separate DB connection per pulse; polling/network calls cannot block it."""
    last_error = None
    while not stop_event.is_set():
        try:
            if not publish_heartbeat(
                engine,
                instance_id=INSTANCE_ID,
                started_at=started_at,
                backend_pid=backend_pid,
                status="ACTIVE" if not LOCK_LOST.is_set() else "FAILED",
                last_error=last_error,
            ):
                last_error = "Authoritative PostgreSQL advisory lock is not held"
                _mark_lock_lost(last_error)
            else:
                last_error = None
        except Exception as exc:
            # Fail closed if heartbeat or database evidence is lost.
            last_error = f"{type(exc).__name__}: {exc}"[:500]
            _mark_lock_lost(last_error)
            LOG.exception("Position worker heartbeat failed")
        stop_event.wait(HEARTBEAT_SECONDS)


def _write_terminal_state(
    engine,
    state: str,
    backend_pid: int,
    started_at: datetime,
    error=None,
) -> None:
    try:
        publish_heartbeat(
            engine,
            instance_id=INSTANCE_ID,
            started_at=started_at,
            backend_pid=backend_pid,
            status=state,
            last_error=error,
        )
    except Exception:
        LOG.exception("Could not persist position worker terminal state")


def run() -> int:
    """Run the observer with a separate durable heartbeat thread.

    Returns the process exit code: EXIT_OK only after an intentional
    shutdown request; EXIT_FAILURE whenever monitoring ended for any other
    reason (database failure, lost advisory lock, supervision failure).
    Exceptions (standby, startup database failure) propagate and also end
    the process non-zero.
    """
    global STOP, LOCK_LOST_REASON
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )
    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)
    engine = create_engine_from_settings(get_settings())
    factory = create_session_factory(engine)
    # Every Hyperliquid request from this process reserves weight in the
    # shared durable budget.
    configure_rate_limit_store(engine, producer=WORKER_ID)
    # Measure this container's offset to the PostgreSQL reference clock
    # before taking any internal timestamp; every heartbeat refreshes it.
    try:
        calibrate(engine)
    except Exception:
        LOG.exception("Reference clock calibration failed at startup")
    lock_connection = None
    heartbeat_stop = threading.Event()
    heartbeat_thread = None
    backend_pid = None
    started_at = utc_now()
    LOCK_LOST.clear()
    LOCK_LOST_REASON = None
    terminal_state = "STOPPED"
    terminal_error = None
    thresholds = load_thresholds()
    evidence_schedule: dict = {}
    try:
        lock_connection = engine.connect()
        backend_pid = lock_connection.execute(
            text("SELECT pg_backend_pid()")
        ).scalar_one()
        acquired = lock_connection.execute(
            text("SELECT pg_try_advisory_lock(:key)"), {"key": LOCK_KEY}
        ).scalar_one()
        lock_connection.commit()
        if not acquired:
            terminal_state = "STANDBY"
            raise RuntimeError("Another position worker owns the monitoring lock")

        if not STOP:
            heartbeat_thread = threading.Thread(
                target=_heartbeat_loop,
                args=(engine, backend_pid, started_at, heartbeat_stop),
                name="position-worker-heartbeat",
                daemon=True,
            )
            heartbeat_thread.start()
        LOG.info("Position observer started instance=%s", INSTANCE_ID)

        while not STOP and not LOCK_LOST.is_set():
            try:
                check_lock(lock_connection, backend_pid)
                releases = pending_releases(factory)
            except Exception as exc:
                terminal_error = f"{type(exc).__name__}: {exc}"[:500]
                LOG.exception("Position worker supervision failed; failing closed")
                LOCK_LOST.set()
                terminal_state = "FAILED"
                break
            # Releases first: revoked wallets free their slots before any
            # activation competes for capacity. No network I/O here.
            for owner, wallet in releases:
                if STOP or LOCK_LOST.is_set():
                    break
                try:
                    result = release_one(
                        factory,
                        owner,
                        wallet,
                        lock_backend_pid=backend_pid,
                    )
                    LOG.info(
                        "Release wallet_suffix=%s result=%s",
                        wallet[-6:],
                        result,
                    )
                except Exception as exc:
                    terminal_error = f"{type(exc).__name__}: {exc}"[:500]
                    LOG.exception(
                        "Release failed; wallet stays RELEASING "
                        "wallet_suffix=%s",
                        wallet[-6:],
                    )
            if STOP or LOCK_LOST.is_set():
                break
            try:
                pending = pending_activations(factory)
            except Exception as exc:
                terminal_error = f"{type(exc).__name__}: {exc}"[:500]
                LOG.exception("Position worker supervision failed; failing closed")
                LOCK_LOST.set()
                terminal_state = "FAILED"
                break
            for owner, wallet in pending:
                if STOP or LOCK_LOST.is_set():
                    break
                try:
                    result = activate_one(
                        factory,
                        owner,
                        wallet,
                        lock_backend_pid=backend_pid,
                    )
                    LOG.info(
                        "Activation wallet_suffix=%s result=%s",
                        wallet[-6:],
                        result,
                    )
                except Exception as exc:
                    terminal_error = f"{type(exc).__name__}: {exc}"[:500]
                    LOG.exception(
                        "Activation failed; wallet stays SUBSCRIBING "
                        "wallet_suffix=%s",
                        wallet[-6:],
                    )
            try:
                wallets = active_wallets(factory)
            except Exception as exc:
                terminal_error = f"{type(exc).__name__}: {exc}"[:500]
                LOG.exception("Position worker supervision failed; failing closed")
                LOCK_LOST.set()
                terminal_state = "FAILED"
                break
            for owner, wallet in wallets:
                if STOP or LOCK_LOST.is_set():
                    break
                try:
                    result = observe_one(
                        factory, owner, wallet, thresholds=thresholds
                    )
                    LOG.info(
                        "Snapshot wallet_suffix=%s result=%s",
                        wallet[-6:],
                        result,
                    )
                except Exception as exc:
                    terminal_error = f"{type(exc).__name__}: {exc}"[:500]
                    LOG.exception(
                        "Position observation failed wallet_suffix=%s",
                        wallet[-6:],
                    )
            if not STOP and not LOCK_LOST.is_set():
                run_evidence_producers(
                    engine,
                    factory,
                    thresholds=thresholds,
                    schedule=evidence_schedule,
                )
            deadline = time.monotonic() + POLL_SECONDS
            while (
                not STOP
                and not LOCK_LOST.is_set()
                and time.monotonic() < deadline
            ):
                time.sleep(min(0.5, max(0, deadline - time.monotonic())))
        if LOCK_LOST.is_set() and terminal_state == "STOPPED":
            # The loop ended because the heartbeat lost the database or
            # the advisory lock, not because a stop was requested: this
            # is a failure even if a shutdown signal arrived meanwhile.
            terminal_state = "FAILED"
            terminal_error = terminal_error or LOCK_LOST_REASON or (
                "Authoritative lock evidence lost"
            )
    except Exception as exc:
        terminal_error = f"{type(exc).__name__}: {exc}"[:500]
        if terminal_state != "STANDBY":
            terminal_state = "FAILED"
        raise
    finally:
        heartbeat_stop.set()
        if heartbeat_thread is not None:
            heartbeat_thread.join(timeout=HEARTBEAT_SECONDS + 1)
        if backend_pid is not None and terminal_state != "STANDBY":
            _write_terminal_state(
                engine,
                terminal_state,
                backend_pid,
                started_at,
                terminal_error,
            )
        if lock_connection is not None:
            lock_connection.close()
        engine.dispose()
        LOG.info(
            "Position observer stopped state=%s exit_code=%s",
            terminal_state,
            EXIT_OK if terminal_state == "STOPPED" else EXIT_FAILURE,
        )
        STOP = False
    return EXIT_OK if terminal_state == "STOPPED" else EXIT_FAILURE


if __name__ == "__main__":
    sys.exit(run())
