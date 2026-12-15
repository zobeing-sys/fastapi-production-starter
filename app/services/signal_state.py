"""
FomoCopy V1 - Day-1 signal state machine.

States:

    LIVE             fresh data, reconciliation verified, no open outage
    SUSPECTED_STALE  data older than the class warning threshold; not yet
                     lost (an open socket is never treated as proof of data)
    DEGRADED         data older than the critical threshold or unverifiable
                     while the transport claims to be up (zombie connection,
                     producer silent, Hyperliquid serving an old state)
    DISCONNECTED     transport lost and nobody is currently retrying
    RECONNECTING     transport lost and a retry is in progress
    BACKFILLING      data resumed, missed transitions are being backfilled
    RECONCILING      data resumed, waiting for verified convergence
    RECOVERED        convergence verified AFTER the recovery started

Rules enforced here:

- A connected transport with stale data is SUSPECTED_STALE, then DEGRADED.
- Any outage (DEGRADED / DISCONNECTED / RECONNECTING / BACKFILLING /
  RECONCILING), any interruption seen since the last evaluation (a fast
  disconnect + reconnect, a failed poll), any evaluator gap longer than the
  worker's catch-up threshold (worker restart, database outage) and any
  checkpoint gap that forced the worker to backfill (recovery_gap_*
  evidence) opens an outage that can only be closed through RECOVERED.
- RECOVERED requires reconciliation VERIFIED with a verification time at or
  after recovery_started_at (which is itself after the outage began). It is
  never assigned before that, and the database enforces that RECOVERED rows
  carry an outage and a recovery start.
- Only actual state changes are persisted to signal_state_transitions.
- Signal-loss incidents are deduplicated per (feed class, subject) through
  open_or_observe_incident and resolved only once the subject is RECOVERED
  (or monitoring of that subject ended).

The transition function is pure. evaluate_and_persist_signal_states() is
the producer (run by the authoritative position worker); read_signal_states()
recomputes states at read time without writing, so health never shows a
state the current evidence no longer supports.

OBSERVATION ONLY. NO TRADING.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import text

from app.services.critical_evidence import (
    MONITORED_WALLETS_SQL,
    REQUIRED_MARKET_FEEDS,
    VERIFIED,
    EvidenceThresholds,
    _age_seconds,
    _aware,
    _iso,
    classify_wallet_reconciliation,
    load_thresholds,
    utc_now,
)
from app.services.feed_freshness import (
    CRITICAL,
    FRESH,
    MARKET_DATA_FEED,
    SOURCE_USER_FEED,
    UNVERIFIED,
    WARNING,
    FeedClassPolicy,
    classify_age,
    load_policies,
)

LOG = logging.getLogger("fomocopy.signal_state")

LIVE = "LIVE"
SUSPECTED_STALE = "SUSPECTED_STALE"
DEGRADED = "DEGRADED"
DISCONNECTED = "DISCONNECTED"
RECONNECTING = "RECONNECTING"
BACKFILLING = "BACKFILLING"
RECONCILING = "RECONCILING"
RECOVERED = "RECOVERED"
RETIRED = "RETIRED"

SIGNAL_STATES = (
    LIVE, SUSPECTED_STALE, DEGRADED, DISCONNECTED, RECONNECTING,
    BACKFILLING, RECONCILING, RECOVERED,
)
HEALTHY_SIGNAL_STATES = frozenset({LIVE, RECOVERED})
LOSS_STATES = frozenset({DEGRADED, DISCONNECTED, RECONNECTING})
RECOVERY_PATH_STATES = frozenset({BACKFILLING, RECONCILING})
# States in which current-state confirmation for the subject is recovery
# work (rate-limit priority P0).
NEEDS_RECOVERY_STATES = LOSS_STATES | RECOVERY_PATH_STATES | {SUSPECTED_STALE}

SIGNAL_FEED_CLASSES = (MARKET_DATA_FEED, SOURCE_USER_FEED)

TRANSPORT_CONNECTED = "CONNECTED"
TRANSPORT_CONNECTING = "CONNECTING"
TRANSPORT_DISCONNECTED = "DISCONNECTED"

# Incident identity per signal subject. service must exist in
# system_connections, so the provider connection ids are reused.
INCIDENT_SERVICE = {
    MARKET_DATA_FEED: "hyperliquid_websocket",
    SOURCE_USER_FEED: "hyperliquid_info",
}


def signal_incident_type(feed_class: str, subject_key: str) -> str:
    return f"SIGNAL_LOSS_{feed_class}_{subject_key.lower()}"


def signal_incident_key(feed_class: str, subject_key: str) -> str:
    incident_type = signal_incident_type(feed_class, subject_key)
    return f"{INCIDENT_SERVICE[feed_class]}:{incident_type}"


@dataclass(frozen=True)
class SignalObservation:
    """Normalized evidence for one signal subject at one moment."""

    transport: str
    freshness: str
    reconciliation: str
    reconciled_at: datetime | None = None
    backfill_pending: bool = False
    interruption_at: datetime | None = None
    reason: str | None = None
    detail: dict | None = None
    # A checkpoint gap that forced a recovery (fill backfill): when the gap
    # started and when the worker detected it. Durable producer evidence.
    recovery_gap_started_at: datetime | None = None
    recovery_gap_detected_at: datetime | None = None


@dataclass(frozen=True)
class SignalRecord:
    state: str
    entered_at: datetime
    evaluated_at: datetime
    outage_started_at: datetime | None = None
    recovery_started_at: datetime | None = None
    previous_state: str | None = None
    reason: str | None = None


def next_signal_state(
    prev: SignalRecord | None,
    obs: SignalObservation,
    now: datetime,
    *,
    evaluator_gap_seconds: float,
    recovered_hold_seconds: float = 0,
) -> SignalRecord:
    """Pure transition function. Never returns RECOVERED before verified
    convergence that happened after the recovery started."""
    outage = _aware(prev.outage_started_at) if prev else None
    recovery = _aware(prev.recovery_started_at) if prev else None
    reason = obs.reason

    if prev is not None:
        last_eval = _aware(prev.evaluated_at)
        gap = (now - last_eval).total_seconds()
        if gap > evaluator_gap_seconds:
            # Nobody watched this subject for a while (worker restart,
            # database outage): treat the gap as an outage.
            outage = outage or last_eval
            reason = reason or "evaluator_gap"
        interruption = _aware(obs.interruption_at)
        if interruption is not None and interruption > last_eval:
            outage = outage or interruption
            reason = reason or "interruption_since_last_evaluation"
    gap_detected = _aware(obs.recovery_gap_detected_at)
    if gap_detected is not None and (
        prev is None or gap_detected > _aware(prev.evaluated_at)
    ):
        # The worker found a checkpoint gap and had to recover (backfill):
        # that is an outage however short it was. Any recovery already in
        # progress restarts, so only a reconciliation newer than this
        # evaluation can close it.
        outage = outage or _aware(obs.recovery_gap_started_at) or gap_detected
        recovery = None
        reason = reason or "recovery_gap_detected"

    if obs.transport == TRANSPORT_DISCONNECTED:
        state, outage, recovery = DISCONNECTED, outage or now, None
        reason = reason or "transport_disconnected"
    elif obs.transport == TRANSPORT_CONNECTING:
        state, outage, recovery = RECONNECTING, outage or now, None
        reason = reason or "transport_reconnecting"
    elif obs.freshness in (CRITICAL, UNVERIFIED):
        state, outage, recovery = DEGRADED, outage or now, None
        reason = reason or (
            "zombie_connection_no_fresh_data"
            if obs.freshness == CRITICAL else "data_unverifiable"
        )
    elif obs.freshness == WARNING:
        # Suspicion only: an existing outage stays open, but a recovery in
        # progress must restart once data is fresh again.
        state, recovery = SUSPECTED_STALE, None
        reason = reason or "data_older_than_warning_threshold"
    elif obs.reconciliation == "MISMATCH":
        state, outage, recovery = RECONCILING, outage or now, recovery or now
        reason = "reconciliation_mismatch_requires_review"
    elif obs.backfill_pending or obs.reconciliation == "UNAVAILABLE":
        state, outage, recovery = BACKFILLING, outage or now, recovery or now
        reason = "backfill_pending"
    elif outage is None and obs.reconciliation == VERIFIED:
        state, recovery = LIVE, None
        reason = None
    else:
        if outage is None:
            # Fresh data but convergence not (or no longer) verified.
            outage = now
        recovery = recovery or now
        reconciled = _aware(obs.reconciled_at)
        converged = (
            obs.reconciliation == VERIFIED
            and reconciled is not None
            and reconciled >= recovery
            and reconciled >= outage
        )
        if not converged:
            state = RECONCILING
            reason = reason or "awaiting_verified_reconciliation"
        elif (
            prev is not None
            and prev.state == RECOVERED
            and (now - _aware(prev.entered_at)).total_seconds()
            >= recovered_hold_seconds
        ):
            state, outage, recovery = LIVE, None, None
            reason = None
        else:
            state = RECOVERED
            reason = "reconciled_after_recovery"

    changed = prev is None or prev.state != state
    return SignalRecord(
        state=state,
        entered_at=now if changed else _aware(prev.entered_at),
        evaluated_at=now,
        outage_started_at=outage,
        recovery_started_at=recovery,
        previous_state=(prev.state if changed else prev.previous_state)
        if prev is not None else None,
        reason=reason,
    )


# ---------------------------------------------------------------------------
# Observations from persisted producer evidence
# ---------------------------------------------------------------------------


def market_observation(
    row: dict | None, now: datetime, policy: FeedClassPolicy,
    thresholds: EvidenceThresholds,
) -> SignalObservation:
    skew = thresholds.source_time_max_skew_seconds
    if row is None:
        return SignalObservation(TRANSPORT_DISCONNECTED, UNVERIFIED, "UNVERIFIED",
                                 reason="no_feed_evidence")
    message_age = _age_seconds(now, row.get("last_message_at"))
    freshness = classify_age(message_age, policy, skew)
    producer = classify_age(_age_seconds(now, row.get("last_published_at")),
                            policy, skew)
    socket = row.get("socket_state")
    reason = None
    if producer in (CRITICAL, UNVERIFIED):
        # The producer stopped publishing: its last socket_state is not
        # evidence of anything any more.
        transport, freshness, reason = TRANSPORT_CONNECTED, CRITICAL, "producer_silent"
    elif socket == "CONNECTED":
        transport = TRANSPORT_CONNECTED
    elif socket == "CONNECTING":
        transport = TRANSPORT_CONNECTING
    else:
        transport = TRANSPORT_DISCONNECTED
    # allMids frames are full-state snapshots: a fresh frame received after
    # the last (re)connect is the feed's verified convergence point.
    last_message = _aware(row.get("last_message_at"))
    connected_at = _aware(row.get("last_connected_at"))
    after_reconnect = last_message is not None and (
        connected_at is None or last_message >= connected_at
    )
    converged = freshness == FRESH and after_reconnect
    reconciliation = VERIFIED if converged else "UNVERIFIED"
    return SignalObservation(
        transport=transport,
        freshness=freshness,
        reconciliation=reconciliation,
        reconciled_at=last_message if reconciliation == VERIFIED else None,
        interruption_at=row.get("last_disconnected_at"),
        reason=reason,
        detail={
            "socket_state": socket,
            "message_age_seconds": message_age,
            "last_message_at": _iso(last_message),
            "last_connected_at": _iso(connected_at),
            "last_disconnected_at": _iso(row.get("last_disconnected_at")),
            "disconnect_count": row.get("disconnect_count"),
        },
    )


def wallet_observation(
    row: dict | None, now: datetime, policy: FeedClassPolicy,
    thresholds: EvidenceThresholds,
) -> SignalObservation:
    skew = thresholds.source_time_max_skew_seconds
    if row is None or row.get("last_attempt_at") is None:
        return SignalObservation(TRANSPORT_DISCONNECTED, UNVERIFIED, "UNVERIFIED",
                                 reason="no_source_evidence")
    attempt_age = _age_seconds(now, row.get("last_attempt_at"))
    if row.get("last_observation_status") == "FETCH_FAILED":
        retrying = (
            attempt_age is not None
            and 0 <= attempt_age <= policy.warning_threshold
        )
        transport = TRANSPORT_CONNECTING if retrying else TRANSPORT_DISCONNECTED
    else:
        transport = TRANSPORT_CONNECTED
    success_age = _age_seconds(now, row.get("last_success_at"))
    freshness = classify_age(success_age, policy, skew)
    reason = None
    success = _aware(row.get("last_success_at"))
    source_time = _aware(row.get("last_source_time"))
    if success is not None and source_time is None:
        freshness = UNVERIFIED
    elif success is not None and abs((success - source_time).total_seconds()) > skew:
        # Polls succeed, but the provider serves an old state: a zombie.
        freshness, reason = CRITICAL, "stale_source_time"
    reconciliation = classify_wallet_reconciliation(row, now, thresholds)
    return SignalObservation(
        transport=transport,
        freshness=freshness,
        reconciliation=reconciliation,
        reconciled_at=row.get("reconciliation_checked_at")
        if reconciliation == VERIFIED else None,
        backfill_pending=row.get("last_observation_status")
        == "RECONCILIATION_UNAVAILABLE",
        interruption_at=row.get("last_failure_at"),
        reason=reason,
        recovery_gap_started_at=row.get("recovery_gap_started_at"),
        recovery_gap_detected_at=row.get("recovery_gap_detected_at"),
        detail={
            "last_observation_status": row.get("last_observation_status"),
            "recovery_gap_started_at": _iso(row.get("recovery_gap_started_at")),
            "recovery_gap_detected_at": _iso(row.get("recovery_gap_detected_at")),
            "success_age_seconds": success_age,
            "consecutive_failures": row.get("consecutive_failures"),
            "reconciliation_status": reconciliation,
        },
    )


def _observations(connection, now, policies, thresholds) -> list[tuple]:
    out: list[tuple] = []
    market_rows = {
        row["feed_key"]: dict(row)
        for row in connection.execute(text("""
            SELECT feed_key, socket_state, last_message_at, last_published_at,
                   last_connected_at, last_disconnected_at, disconnect_count
            FROM market_feed_freshness WHERE feed_key = ANY(:keys)
        """), {"keys": list(REQUIRED_MARKET_FEEDS)}).mappings().all()
    }
    for key in REQUIRED_MARKET_FEEDS:
        out.append((MARKET_DATA_FEED, key, market_observation(
            market_rows.get(key), now, policies[MARKET_DATA_FEED], thresholds)))
    wallet_rows = connection.execute(text(f"""
        SELECT m.wallet_address, e.last_attempt_at, e.last_success_at,
               e.last_source_time, e.last_failure_at, e.consecutive_failures,
               e.last_observation_status, e.reconciliation_status,
               e.reconciliation_checked_at, e.recovery_gap_started_at,
               e.recovery_gap_detected_at
        FROM ({MONITORED_WALLETS_SQL}) m
        LEFT JOIN wallet_source_evidence e ON e.wallet_address = m.wallet_address
        ORDER BY m.wallet_address
    """)).mappings().all()
    for row in wallet_rows:
        data = dict(row)
        evidence = data if data.get("last_attempt_at") is not None else None
        out.append((SOURCE_USER_FEED, data["wallet_address"], wallet_observation(
            evidence, now, policies[SOURCE_USER_FEED], thresholds)))
    return out


def _stored(connection, *, for_update: bool) -> dict[tuple[str, str], SignalRecord]:
    rows = connection.execute(text(
        "SELECT feed_class, subject_key, state, previous_state, entered_at, "
        "evaluated_at, outage_started_at, recovery_started_at, reason "
        "FROM signal_states" + (" FOR UPDATE" if for_update else "")
    )).mappings().all()
    return {
        (r["feed_class"], r["subject_key"]): SignalRecord(
            state=r["state"], entered_at=r["entered_at"],
            evaluated_at=r["evaluated_at"],
            outage_started_at=r["outage_started_at"],
            recovery_started_at=r["recovery_started_at"],
            previous_state=r["previous_state"], reason=r["reason"],
        )
        for r in rows
    }


def _gap_seconds(thresholds: EvidenceThresholds) -> int:
    """Evaluator gap that counts as an outage.

    Aligned with the worker's catch-up threshold: a gap long enough to make
    the worker backfill (reconciliation_gap_seconds) is also long enough to
    open an outage here. Never longer than reconciliation_stale_seconds.
    """
    return min(thresholds.reconciliation_gap_seconds,
               thresholds.reconciliation_stale_seconds)


def _summarize(states: dict[tuple[str, str], dict]) -> dict:
    by_class: dict[str, dict] = {}
    for feed_class in SIGNAL_FEED_CLASSES:
        subjects = {
            subject: value for (fc, subject), value in states.items()
            if fc == feed_class
        }
        counts: dict[str, int] = {}
        for value in subjects.values():
            counts[value["state"]] = counts.get(value["state"], 0) + 1
        healthy = bool(subjects) and all(
            v["state"] in HEALTHY_SIGNAL_STATES for v in subjects.values()
        )
        worst = None
        for candidate in (DISCONNECTED, DEGRADED, RECONNECTING, BACKFILLING,
                          RECONCILING, SUSPECTED_STALE, RECOVERED, LIVE):
            if candidate in counts:
                worst = candidate
                break
        by_class[feed_class] = {
            "state": worst or "NO_SUBJECTS",
            "all_live_or_recovered": healthy,
            "counts": counts,
            "subjects": {
                (s[-6:] if feed_class == SOURCE_USER_FEED else s): {
                    "state": v["state"], "reason": v["reason"],
                    "entered_at": v["entered_at"],
                    "outage_started_at": v["outage_started_at"],
                }
                for s, v in subjects.items()
            },
        }
    return by_class


def _record_dict(record: SignalRecord) -> dict:
    return {
        "state": record.state,
        "reason": record.reason,
        "entered_at": _iso(record.entered_at),
        "outage_started_at": _iso(record.outage_started_at),
        "recovery_started_at": _iso(record.recovery_started_at),
    }


def read_signal_states(
    connection,
    *,
    now: datetime | None = None,
    thresholds: EvidenceThresholds | None = None,
    policies: dict | None = None,
) -> dict:
    """Read-time evaluation; never writes. Fails closed to UNVERIFIED."""
    now = now or utc_now()
    thresholds = thresholds or load_thresholds()
    policies = policies or load_policies(thresholds=thresholds)
    try:
        with connection.begin_nested():
            stored = _stored(connection, for_update=False)
            states = {}
            for feed_class, subject, obs in _observations(
                connection, now, policies, thresholds
            ):
                record = next_signal_state(
                    stored.get((feed_class, subject)), obs, now,
                    evaluator_gap_seconds=_gap_seconds(thresholds),
                )
                states[(feed_class, subject)] = _record_dict(record)
    except Exception as exc:
        LOG.warning("Signal state read failed: %s", type(exc).__name__)
        return {
            feed_class: {"state": UNVERIFIED, "all_live_or_recovered": False,
                         "reason": "signal_state_read_failed"}
            for feed_class in SIGNAL_FEED_CLASSES
        }
    return _summarize(states)


def read_subject_signal_states(
    connection,
    wallet: str,
    *,
    now: datetime,
    thresholds: EvidenceThresholds | None = None,
) -> dict[str, str]:
    """Read-time state of every market feed and of one exact wallet.

    ``read_signal_states`` shortens wallets for display; a decision needs the
    exact subject. A wallet that is not monitored has no entry. Never writes.
    """
    thresholds = thresholds or load_thresholds()
    policies = load_policies(thresholds=thresholds)
    stored = _stored(connection, for_update=False)
    return {
        subject: next_signal_state(
            stored.get((feed_class, subject)), obs, now,
            evaluator_gap_seconds=_gap_seconds(thresholds),
        ).state
        for feed_class, subject, obs in _observations(
            connection, now, policies, thresholds)
        if feed_class == MARKET_DATA_FEED or subject == wallet.lower()
    }


def stored_signal_state(connection, feed_class: str, subject_key: str) -> str | None:
    return connection.execute(text("""
        SELECT state FROM signal_states
        WHERE feed_class = :fc AND subject_key = :subject
    """), {"fc": feed_class, "subject": subject_key}).scalar_one_or_none()


def evaluate_and_persist_signal_states(
    connection,
    *,
    now: datetime | None = None,
    thresholds: EvidenceThresholds | None = None,
    policies: dict | None = None,
) -> dict:
    """Producer: evaluate every signal subject and persist changes.

    Runs inside the caller's transaction. One advisory transaction lock
    serializes evaluators so two processes can never interleave
    transitions for the same subject.
    """
    from app.services.service_incidents import (
        open_or_observe_incident,
        resolve_incident_by_key,
    )

    now = now or utc_now()
    thresholds = thresholds or load_thresholds()
    policies = policies or load_policies(thresholds=thresholds)
    connection.execute(text(
        "SELECT pg_advisory_xact_lock(hashtextextended('fomocopy_signal_state', 0))"
    ))
    stored = _stored(connection, for_update=True)
    seen: set[tuple[str, str]] = set()
    transitions: list[dict] = []
    results: dict[tuple[str, str], dict] = {}
    for feed_class, subject, obs in _observations(
        connection, now, policies, thresholds
    ):
        key = (feed_class, subject)
        seen.add(key)
        prev = stored.get(key)
        record = next_signal_state(
            prev, obs, now, evaluator_gap_seconds=_gap_seconds(thresholds)
        )
        results[key] = _record_dict(record)
        detail = json.dumps({"observation": obs.detail or {}}, default=str)
        connection.execute(text("""
            INSERT INTO signal_states
                (feed_class, subject_key, state, previous_state, entered_at,
                 evaluated_at, outage_started_at, recovery_started_at, reason,
                 detail)
            VALUES (:fc, :subject, :state, :previous, :entered, :evaluated,
                    :outage, :recovery, :reason, CAST(:detail AS jsonb))
            ON CONFLICT (feed_class, subject_key) DO UPDATE SET
                state = EXCLUDED.state,
                previous_state = EXCLUDED.previous_state,
                entered_at = EXCLUDED.entered_at,
                evaluated_at = EXCLUDED.evaluated_at,
                outage_started_at = EXCLUDED.outage_started_at,
                recovery_started_at = EXCLUDED.recovery_started_at,
                reason = EXCLUDED.reason,
                detail = EXCLUDED.detail
        """), {
            "fc": feed_class, "subject": subject, "state": record.state,
            "previous": record.previous_state, "entered": record.entered_at,
            "evaluated": record.evaluated_at, "outage": record.outage_started_at,
            "recovery": record.recovery_started_at, "reason": record.reason,
            "detail": detail,
        })
        if prev is not None and prev.state == record.state:
            continue
        from_state = prev.state if prev is not None else None
        _insert_transition(connection, feed_class, subject, from_state,
                           record.state, record.reason, now, obs.detail or {})
        transitions.append({"feed_class": feed_class,
                            "subject": subject[-6:] if feed_class == SOURCE_USER_FEED
                            else subject,
                            "from": from_state, "to": record.state})
        if record.state in LOSS_STATES:
            open_or_observe_incident(
                connection,
                service=INCIDENT_SERVICE[feed_class],
                incident_type=signal_incident_type(feed_class, subject),
                severity="HIGH",
                evidence={"feed_class": feed_class,
                          "subject_suffix": subject[-6:],
                          "signal_state": record.state,
                          "reason": record.reason},
                observed_at=now,
            )
        elif record.state == RECOVERED:
            resolve_incident_by_key(
                connection,
                incident_key=signal_incident_key(feed_class, subject),
                evidence={"signal_state": RECOVERED,
                          "reconciled_after": _iso(record.recovery_started_at)},
                resolved_at=now,
            )
    # Subjects no longer monitored (consent revoked, wallet released).
    for (feed_class, subject), prev in stored.items():
        if (feed_class, subject) in seen:
            continue
        connection.execute(text("""
            DELETE FROM signal_states
            WHERE feed_class = :fc AND subject_key = :subject
        """), {"fc": feed_class, "subject": subject})
        _insert_transition(connection, feed_class, subject, prev.state, RETIRED,
                           "monitoring_ended", now, {})
        resolve_incident_by_key(
            connection,
            incident_key=signal_incident_key(feed_class, subject),
            evidence={"monitoring_ended": True},
            resolved_at=now,
        )
        transitions.append({"feed_class": feed_class, "subject": subject[-6:],
                            "from": prev.state, "to": RETIRED})
    return {
        "evaluated_at": _iso(now),
        "subjects": len(results),
        "transitions": transitions,
        "recovery_active": any(
            value["state"] in NEEDS_RECOVERY_STATES for value in results.values()
        ),
        "summary": _summarize(results),
    }


def _insert_transition(connection, feed_class, subject, from_state, to_state,
                       reason, now, evidence) -> None:
    connection.execute(text("""
        INSERT INTO signal_state_transitions
            (feed_class, subject_key, from_state, to_state, reason,
             occurred_at, evidence)
        VALUES (:fc, :subject, :from_state, :to_state, :reason, :now,
                CAST(:evidence AS jsonb))
    """), {"fc": feed_class, "subject": subject, "from_state": from_state,
           "to_state": to_state, "reason": reason, "now": now,
           "evidence": json.dumps(evidence, default=str)})

