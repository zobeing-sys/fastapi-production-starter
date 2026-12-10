"""
FomoCopy V1 - Day-1 reconciliation vocabulary and execution readiness.

Reconciliation vocabulary (public, per monitored wallet and aggregate):

    CONSISTENT          continuous reconciliation verified against current
                        state; no outage was involved
    MISMATCH_DETECTED   replay did not converge; not yet flagged for review
    RECONCILING         reconciliation pending: backfill retrying, check
                        stale or never verified (convergence NOT verified)
    RECONCILED          convergence verified after a gap or outage (fill
                        backfill converged, operator-reviewed convergence or
                        signal RECOVERED)
    REQUIRES_REVIEW     mismatch with an incident flagged REQUIRES_REVIEW

The internal database semantics (wallet_source_evidence.reconciliation_status
VERIFIED / MISMATCH / UNAVAILABLE / UNVERIFIED) are unchanged; this is a
read-only projection. RECONCILED and CONSISTENT are only ever derived from a
fresh VERIFIED check, so neither is reported without verified convergence.

Execution readiness (informational foundation states; trading stays
DISABLED whatever the state):

    NOT_APPLICABLE_DAY_1    components that do not exist on Day 1 (order
                            execution, the user's own account feed)
    FOUNDATION_READY        every Day-1 foundation check passed
    BLOCKED_SAFE_MODE       Global Health SAFE_MODE or database unavailable
    BLOCKED_CLOCK_HEALTH    clock evidence not VERIFIED
    BLOCKED_RECONCILIATION  any wallet not CONSISTENT / RECONCILED
    BLOCKED_STALE_SIGNAL    a signal not LIVE / RECOVERED, a Day-1 feed class
                            not FRESH, or the foundation degraded
    BLOCKED_ASSET_RISK      Asset Risk not VERIFIED or its feed not FRESH
    BLOCKED_RATE_LIMIT      provider limit unknown, throttled, P0 starved or
                            limiter evidence missing / stale

OBSERVATION ONLY. NO TRADING.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import text

from app.services.critical_evidence import (
    MONITORED_WALLETS_SQL,
    VERIFIED,
    EvidenceThresholds,
    classify_wallet_reconciliation,
)
from app.services.feed_freshness import (
    ASSET_RISK_DATA_FEED,
    DAY1_REQUIRED_FEED_CLASSES,
    FRESH,
    USER_ACCOUNT_FEED,
)
from app.services.signal_state import (
    RECOVERED,
    SIGNAL_FEED_CLASSES,
)

CONSISTENT = "CONSISTENT"
MISMATCH_DETECTED = "MISMATCH_DETECTED"
RECONCILING = "RECONCILING"
RECONCILED = "RECONCILED"
REQUIRES_REVIEW = "REQUIRES_REVIEW"
RECONCILIATION_STATES = (
    CONSISTENT, MISMATCH_DETECTED, RECONCILING, RECONCILED, REQUIRES_REVIEW,
)
CONVERGED_STATES = frozenset({CONSISTENT, RECONCILED})
CONVERGENCE_METHODS = frozenset({"FILL_BACKFILL", "OPERATOR_REVIEWED"})

NOT_APPLICABLE_DAY_1 = "NOT_APPLICABLE_DAY_1"
FOUNDATION_READY = "FOUNDATION_READY"
BLOCKED_STALE_SIGNAL = "BLOCKED_STALE_SIGNAL"
BLOCKED_ASSET_RISK = "BLOCKED_ASSET_RISK"
BLOCKED_SAFE_MODE = "BLOCKED_SAFE_MODE"
BLOCKED_RECONCILIATION = "BLOCKED_RECONCILIATION"
BLOCKED_RATE_LIMIT = "BLOCKED_RATE_LIMIT"
BLOCKED_CLOCK_HEALTH = "BLOCKED_CLOCK_HEALTH"
EXECUTION_READINESS_STATES = (
    NOT_APPLICABLE_DAY_1, FOUNDATION_READY, BLOCKED_STALE_SIGNAL,
    BLOCKED_ASSET_RISK, BLOCKED_SAFE_MODE, BLOCKED_RECONCILIATION,
    BLOCKED_RATE_LIMIT, BLOCKED_CLOCK_HEALTH,
)
# Primary state precedence, most severe first.
BLOCKER_PRECEDENCE = (
    BLOCKED_SAFE_MODE, BLOCKED_CLOCK_HEALTH, BLOCKED_RECONCILIATION,
    BLOCKED_STALE_SIGNAL, BLOCKED_ASSET_RISK, BLOCKED_RATE_LIMIT,
)

_VOCAB_PRIORITY = (
    REQUIRES_REVIEW, MISMATCH_DETECTED, RECONCILING, RECONCILED, CONSISTENT,
)


def classify_reconciliation_state(
    classified: str,
    *,
    method: str | None,
    review_flagged: bool,
    signal_state: str | None,
) -> str:
    """Map one wallet's internal reconciliation evidence to the vocabulary."""
    if classified == "MISMATCH":
        return REQUIRES_REVIEW if review_flagged else MISMATCH_DETECTED
    if classified != VERIFIED:
        # UNAVAILABLE (backfill retrying), STALE, UNVERIFIED: not converged.
        return RECONCILING
    if signal_state == RECOVERED or method in CONVERGENCE_METHODS:
        return RECONCILED
    return CONSISTENT


def reconciliation_vocabulary(
    connection,
    *,
    now: datetime,
    thresholds: EvidenceThresholds,
    signal_subject_states: dict[str, str] | None = None,
) -> dict:
    signal_subject_states = signal_subject_states or {}
    rows = connection.execute(text(f"""
        SELECT m.wallet_address, e.reconciliation_status,
               e.reconciliation_method, e.reconciliation_checked_at
        FROM ({MONITORED_WALLETS_SQL}) m
        LEFT JOIN wallet_source_evidence e ON e.wallet_address = m.wallet_address
        ORDER BY m.wallet_address
    """)).mappings().all()
    review = connection.execute(text("""
        SELECT incident_type FROM service_incidents
        WHERE lifecycle_status = 'REQUIRES_REVIEW'
          AND incident_type LIKE 'RECONCILIATION_MISMATCH_%'
    """)).scalars().all()
    review_wallets = {t[len("RECONCILIATION_MISMATCH_"):] for t in review}
    wallets: dict[str, dict] = {}
    for row in rows:
        wallet = row["wallet_address"]
        classified = classify_wallet_reconciliation(dict(row), now, thresholds)
        state = classify_reconciliation_state(
            classified,
            method=row["reconciliation_method"],
            review_flagged=wallet in review_wallets,
            signal_state=signal_subject_states.get(wallet[-6:]),
        )
        wallets[wallet[-6:]] = {
            "state": state,
            "internal_status": classified,
            "method": row["reconciliation_method"],
            "convergence_verified": state in CONVERGED_STATES,
        }
    unmonitored_mismatches = connection.execute(text(f"""
        SELECT count(*) FROM wallet_source_evidence
        WHERE reconciliation_status = 'MISMATCH'
          AND wallet_address NOT IN (SELECT wallet_address
                                     FROM ({MONITORED_WALLETS_SQL}) m)
    """)).scalar_one()
    states = {value["state"] for value in wallets.values()}
    if unmonitored_mismatches:
        states.add(REQUIRES_REVIEW)
    aggregate = next((s for s in _VOCAB_PRIORITY if s in states), None)
    return {
        "state": aggregate,
        "reason": None if wallets else "no_monitored_wallets",
        "wallets": wallets,
        "unmonitored_unresolved_mismatches": unmonitored_mismatches,
        "vocabulary": list(RECONCILIATION_STATES),
    }


def execution_readiness(
    *,
    global_state: str,
    database_available: bool,
    critical: dict[str, str],
    feed_freshness: dict[str, dict],
    signal_states: dict[str, dict],
    reconciliation: dict,
    rate_limit: dict,
) -> dict:
    """Informational Day-1 readiness. Never enables trading."""
    blockers: dict[str, list[str]] = {}

    def block(state: str, reason: str) -> None:
        blockers.setdefault(state, []).append(reason)

    if not database_available:
        block(BLOCKED_SAFE_MODE, "database_unavailable")
    if global_state in ("SAFE_MODE", "UNAVAILABLE"):
        block(BLOCKED_SAFE_MODE, f"global_health:{global_state}")
    if critical.get("clock") != VERIFIED:
        block(BLOCKED_CLOCK_HEALTH, f"clock:{critical.get('clock', 'UNVERIFIED')}")
    if critical.get("reconciliation") != VERIFIED:
        block(BLOCKED_RECONCILIATION,
              f"reconciliation:{critical.get('reconciliation', 'UNVERIFIED')}")
    vocab_state = reconciliation.get("state")
    if vocab_state not in CONVERGED_STATES:
        block(BLOCKED_RECONCILIATION, f"reconciliation_state:{vocab_state}")
    for feed_class in SIGNAL_FEED_CLASSES:
        value = signal_states.get(feed_class) or {}
        if not value.get("all_live_or_recovered"):
            block(BLOCKED_STALE_SIGNAL,
                  f"signal:{feed_class}:{value.get('state', 'UNVERIFIED')}")
    for feed_class in DAY1_REQUIRED_FEED_CLASSES:
        status = (feed_freshness.get(feed_class) or {}).get("health_status")
        if status != FRESH:
            target = (
                BLOCKED_ASSET_RISK if feed_class == ASSET_RISK_DATA_FEED
                else BLOCKED_STALE_SIGNAL
            )
            block(target, f"feed:{feed_class}:{status or 'UNVERIFIED'}")
    for item in ("market_feed", "source_state", "position_worker", "watchdog"):
        if critical.get(item) != VERIFIED:
            block(BLOCKED_STALE_SIGNAL, f"{item}:{critical.get(item, 'UNVERIFIED')}")
    if critical.get("asset_risk") != VERIFIED:
        block(BLOCKED_ASSET_RISK,
              f"asset_risk:{critical.get('asset_risk', 'NOT_AVAILABLE')}")
    if rate_limit.get("status") != "OK":
        block(BLOCKED_RATE_LIMIT,
              f"rate_limit:{rate_limit.get('provider')}:"
              f"{rate_limit.get('status', 'UNVERIFIED')}")
    if global_state != "HEALTHY" and not blockers:
        # Never report FOUNDATION_READY unless Global Health is HEALTHY.
        block(BLOCKED_STALE_SIGNAL, f"global_health:{global_state}")

    primary = next(
        (state for state in BLOCKER_PRECEDENCE if state in blockers),
        FOUNDATION_READY,
    )
    signal_component = (
        BLOCKED_STALE_SIGNAL if BLOCKED_STALE_SIGNAL in blockers else FOUNDATION_READY
    )
    return {
        "state": primary,
        "blockers": blockers,
        "blocked_by": [s for s in BLOCKER_PRECEDENCE if s in blockers],
        "components": {
            "order_execution": NOT_APPLICABLE_DAY_1,
            "user_account_feed": NOT_APPLICABLE_DAY_1
            if (feed_freshness.get(USER_ACCOUNT_FEED) or {}).get("health_status")
            in (None, NOT_APPLICABLE_DAY_1) else BLOCKED_STALE_SIGNAL,
            "signal": signal_component,
            "reconciliation": BLOCKED_RECONCILIATION
            if BLOCKED_RECONCILIATION in blockers else FOUNDATION_READY,
            "asset_risk": BLOCKED_ASSET_RISK
            if BLOCKED_ASSET_RISK in blockers else FOUNDATION_READY,
            "clock": BLOCKED_CLOCK_HEALTH
            if BLOCKED_CLOCK_HEALTH in blockers else FOUNDATION_READY,
            "rate_limit": BLOCKED_RATE_LIMIT
            if BLOCKED_RATE_LIMIT in blockers else FOUNDATION_READY,
            "safe_mode": BLOCKED_SAFE_MODE
            if BLOCKED_SAFE_MODE in blockers else FOUNDATION_READY,
        },
        "informational_only": True,
        "trading": "disabled",
        "execution": "DISABLED",
    }


def unavailable_readiness(reason: str = "database_unavailable") -> dict:
    """Readiness when no evidence can be read at all (fail closed)."""
    return {
        "state": BLOCKED_SAFE_MODE,
        "blockers": {BLOCKED_SAFE_MODE: [reason]},
        "blocked_by": [BLOCKED_SAFE_MODE],
        "components": {
            "order_execution": NOT_APPLICABLE_DAY_1,
            "user_account_feed": NOT_APPLICABLE_DAY_1,
        },
        "informational_only": True,
        "trading": "disabled",
        "execution": "DISABLED",
    }
