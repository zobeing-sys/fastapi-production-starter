"""
FomoCopy V1 - Day-1 feed classes and feed-specific freshness.

Every evidence stream belongs to one feed class, and each class has its own
freshness policy. There is deliberately no universal inactivity threshold:
a heartbeat that is 20 s old is a problem, an asset-risk evaluation that is
20 s old is perfectly fresh.

For each class this module reports:

- freshness_target    expected update interval when everything is healthy
- warning_threshold   age beyond which the class is WARNING
- critical_threshold  age beyond which the class is CRITICAL
- last_update_at      oldest last-update across the class's subjects (the
                      class is only as fresh as its stalest subject)
- health_status       FRESH / WARNING / CRITICAL / UNVERIFIED /
                      NOT_APPLICABLE_DAY_1, recomputed at read time
- recovery_condition  what must be true for the class to be FRESH again

Critical thresholds default to the existing Day-1 evidence thresholds
(app.services.critical_evidence.EvidenceThresholds) so this module can never
call a feed fresh that Global Health already considers stale.

Thresholds are overridable with FOMOCOPY_FEED_<CLASS>_<FIELD> (seconds), for
example FOMOCOPY_FEED_MARKET_DATA_FEED_WARNING_THRESHOLD=20. Invalid or
non-monotonic overrides (target < warning < critical) keep safe defaults.

OBSERVATION ONLY. NO TRADING.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, replace
from datetime import datetime

from sqlalchemy import text

from app.services.critical_evidence import (
    MONITORED_WALLETS_SQL,
    REQUIRED_MARKET_FEEDS,
    EvidenceThresholds,
    _age_seconds,
    _aware,
    _iso,
    load_thresholds,
    utc_now,
)

LOG = logging.getLogger("fomocopy.feed_freshness")

INFRASTRUCTURE_HEARTBEAT = "INFRASTRUCTURE_HEARTBEAT"
MARKET_DATA_FEED = "MARKET_DATA_FEED"
SOURCE_USER_FEED = "SOURCE_USER_FEED"
RECONCILIATION_JOB = "RECONCILIATION_JOB"
ASSET_RISK_DATA_FEED = "ASSET_RISK_DATA_FEED"
USER_ACCOUNT_FEED = "USER_ACCOUNT_FEED"

FEED_CLASSES = (
    INFRASTRUCTURE_HEARTBEAT,
    MARKET_DATA_FEED,
    SOURCE_USER_FEED,
    RECONCILIATION_JOB,
    ASSET_RISK_DATA_FEED,
    USER_ACCOUNT_FEED,
)
# Classes whose freshness is required on Day 1.
DAY1_REQUIRED_FEED_CLASSES = FEED_CLASSES[:-1]

FRESH = "FRESH"
WARNING = "WARNING"
CRITICAL = "CRITICAL"
UNVERIFIED = "UNVERIFIED"
NOT_APPLICABLE_DAY_1 = "NOT_APPLICABLE_DAY_1"

# Worker heartbeats that make up INFRASTRUCTURE_HEARTBEAT.
HEARTBEAT_WORKERS = (
    ("position-monitor-primary", "position_monitor"),
    ("public-market-primary", "market_data"),
)


@dataclass(frozen=True)
class FeedClassPolicy:
    feed_class: str
    freshness_target: int
    warning_threshold: int
    critical_threshold: int
    recovery_condition: str
    day1_active: bool = True

    def as_dict(self) -> dict:
        return {
            "freshness_target_seconds": self.freshness_target,
            "warning_threshold_seconds": self.warning_threshold,
            "critical_threshold_seconds": self.critical_threshold,
            "recovery_condition": self.recovery_condition,
        }


def default_policies(thresholds: EvidenceThresholds) -> dict[str, FeedClassPolicy]:
    t = thresholds
    return {
        INFRASTRUCTURE_HEARTBEAT: FeedClassPolicy(
            INFRASTRUCTURE_HEARTBEAT, 10, 20, 30,
            "Every Day-1 worker publishes a heartbeat newer than the warning "
            "threshold; the position worker also holds its advisory lock.",
        ),
        MARKET_DATA_FEED: FeedClassPolicy(
            MARKET_DATA_FEED, 10, max(1, t.market_feed_stale_seconds * 2 // 3),
            t.market_feed_stale_seconds,
            "A new allMids data frame (not just an open socket) newer than the "
            "warning threshold, published by a live producer, and a full "
            "snapshot received after the last reconnect.",
        ),
        SOURCE_USER_FEED: FeedClassPolicy(
            SOURCE_USER_FEED, 15, max(1, t.source_state_stale_seconds * 3 // 4),
            t.source_state_stale_seconds,
            "Every monitored wallet has an accepted, validated public snapshot "
            "newer than the warning threshold whose Hyperliquid source time is "
            "within the allowed skew. Quiet traders stay fresh through "
            "snapshots; position changes are not required.",
        ),
        RECONCILIATION_JOB: FeedClassPolicy(
            RECONCILIATION_JOB, 15, max(1, t.reconciliation_stale_seconds // 2),
            t.reconciliation_stale_seconds,
            "Every monitored wallet has a reconciliation check newer than the "
            "warning threshold that verified convergence to current state.",
        ),
        ASSET_RISK_DATA_FEED: FeedClassPolicy(
            ASSET_RISK_DATA_FEED, t.asset_risk_check_interval_seconds,
            max(1, t.asset_risk_stale_seconds * 2 // 3), t.asset_risk_stale_seconds,
            "The Asset Risk producer ran and reported AVAILABLE more recently "
            "than the warning threshold.",
        ),
        USER_ACCOUNT_FEED: FeedClassPolicy(
            USER_ACCOUNT_FEED, 5, 15, 30,
            "Prepared for later phases: a user's own account feed only exists "
            "once execution exists. Not evaluated on Day 1.",
            day1_active=False,
        ),
    }


def load_policies(
    environ: dict[str, str] | None = None,
    thresholds: EvidenceThresholds | None = None,
) -> dict[str, FeedClassPolicy]:
    env = os.environ if environ is None else environ
    policies = default_policies(thresholds or load_thresholds(env))
    for feed_class, policy in list(policies.items()):
        overrides: dict[str, int] = {}
        for field in ("freshness_target", "warning_threshold", "critical_threshold"):
            raw = env.get(f"FOMOCOPY_FEED_{feed_class}_{field.upper()}")
            if raw is None or not str(raw).strip():
                continue
            try:
                value = int(str(raw).strip())
            except ValueError:
                LOG.warning("Ignoring invalid feed threshold %s.%s", feed_class, field)
                continue
            if value <= 0:
                LOG.warning("Ignoring non-positive feed threshold %s.%s",
                            feed_class, field)
                continue
            overrides[field] = value
        candidate = replace(policy, **overrides)
        if not (
            candidate.freshness_target
            <= candidate.warning_threshold
            < candidate.critical_threshold
        ):
            LOG.warning("Feed thresholds for %s are not ordered; using defaults",
                        feed_class)
            candidate = policy
        policies[feed_class] = candidate
    return policies


def classify_age(
    age: float | None, policy: FeedClassPolicy, max_skew_seconds: int
) -> str:
    """Status for one age. Missing or future timestamps are never fresh."""
    if not policy.day1_active:
        return NOT_APPLICABLE_DAY_1
    if age is None or age < -max_skew_seconds:
        return UNVERIFIED
    if age > policy.critical_threshold:
        return CRITICAL
    if age > policy.warning_threshold:
        return WARNING
    return FRESH


_SEVERITY = (CRITICAL, UNVERIFIED, WARNING, FRESH)


def _worst(statuses: list[str]) -> str:
    if not statuses:
        return UNVERIFIED
    for candidate in _SEVERITY:
        if candidate in statuses:
            return candidate
    return UNVERIFIED


def _class_result(
    policy: FeedClassPolicy,
    subjects: dict[str, datetime | None],
    now: datetime,
    max_skew: int,
    *,
    reason_if_empty: str,
    overrides: dict[str, str] | None = None,
) -> dict:
    """Aggregate per-subject last updates into one class result."""
    overrides = overrides or {}
    per_subject: dict[str, dict] = {}
    for key, stamp in subjects.items():
        age = _age_seconds(now, stamp)
        status = overrides.get(key) or classify_age(age, policy, max_skew)
        per_subject[key] = {
            "last_update_at": _iso(stamp),
            "age_seconds": age,
            "health_status": status,
        }
    stamps = [_aware(s) for s in subjects.values() if s is not None]
    if not policy.day1_active:
        status = NOT_APPLICABLE_DAY_1
    elif not subjects:
        status = UNVERIFIED
    else:
        status = _worst([v["health_status"] for v in per_subject.values()])
    oldest = min(stamps) if stamps and len(stamps) == len(subjects) else None
    oldest_age = _age_seconds(now, oldest)
    return {
        "feed_class": policy.feed_class,
        **policy.as_dict(),
        "last_update_at": _iso(oldest),
        "age_seconds": oldest_age,
        "within_target": (
            oldest_age is not None and 0 <= oldest_age <= policy.freshness_target
        ),
        "health_status": status,
        "subjects": len(subjects),
        "subject_status": per_subject,
        "reason": reason_if_empty if not subjects and policy.day1_active else None,
    }


def collect_feed_freshness(
    connection,
    *,
    now: datetime | None = None,
    policies: dict[str, FeedClassPolicy] | None = None,
    thresholds: EvidenceThresholds | None = None,
) -> dict[str, dict]:
    """Per-class freshness recomputed from persisted producer timestamps.

    Each class is read in its own savepoint; a failed read reports that
    class UNVERIFIED without affecting the others (fail closed).
    """
    now = now or utc_now()
    thresholds = thresholds or load_thresholds()
    policies = policies or load_policies(thresholds=thresholds)
    skew = thresholds.source_time_max_skew_seconds
    result: dict[str, dict] = {}

    def guarded(feed_class: str, fn) -> None:
        try:
            with connection.begin_nested():
                result[feed_class] = fn()
        except Exception as exc:
            LOG.warning("Feed freshness %s unavailable: %s", feed_class,
                        type(exc).__name__)
            result[feed_class] = {
                "feed_class": feed_class,
                **policies[feed_class].as_dict(),
                "last_update_at": None,
                "health_status": UNVERIFIED,
                "reason": "freshness_read_failed",
            }

    def heartbeat():
        rows = {
            row["id"]: row
            for row in connection.execute(text("""
                SELECT id, role, state, heartbeat_at FROM worker_registry
                WHERE id = ANY(:ids)
            """), {"ids": [w for w, _ in HEARTBEAT_WORKERS]}).mappings().all()
        }
        subjects: dict[str, datetime | None] = {}
        overrides: dict[str, str] = {}
        for worker_id, role in HEARTBEAT_WORKERS:
            row = rows.get(worker_id)
            subjects[worker_id] = row["heartbeat_at"] if row else None
            if row is None or row["role"] != role:
                overrides[worker_id] = UNVERIFIED
            elif row["state"] in ("FAILED", "STOPPED"):
                overrides[worker_id] = CRITICAL
        return _class_result(
            policies[INFRASTRUCTURE_HEARTBEAT], subjects, now, skew,
            reason_if_empty="no_worker_heartbeats", overrides=overrides,
        )

    def market():
        rows = {
            row["feed_key"]: row
            for row in connection.execute(text("""
                SELECT feed_key, last_message_at, last_published_at
                FROM market_feed_freshness WHERE feed_key = ANY(:keys)
            """), {"keys": list(REQUIRED_MARKET_FEEDS)}).mappings().all()
        }
        policy = policies[MARKET_DATA_FEED]
        subjects: dict[str, datetime | None] = {}
        overrides: dict[str, str] = {}
        for key in REQUIRED_MARKET_FEEDS:
            row = rows.get(key)
            subjects[key] = row["last_message_at"] if row else None
            if row is not None:
                # A producer that stopped publishing cannot vouch for data.
                producer = classify_age(
                    _age_seconds(now, row["last_published_at"]), policy, skew
                )
                if producer in (CRITICAL, UNVERIFIED):
                    overrides[key] = producer
        return _class_result(policy, subjects, now, skew,
                             reason_if_empty="no_market_feeds",
                             overrides=overrides)

    def wallet_rows():
        return connection.execute(text(f"""
            SELECT m.wallet_address, e.last_success_at, e.last_source_time,
                   e.reconciliation_status, e.reconciliation_checked_at
            FROM ({MONITORED_WALLETS_SQL}) m
            LEFT JOIN wallet_source_evidence e
                   ON e.wallet_address = m.wallet_address
            ORDER BY m.wallet_address
        """)).mappings().all()

    def source():
        rows = wallet_rows()
        subjects = {r["wallet_address"][-6:]: r["last_success_at"] for r in rows}
        overrides = {}
        for r in rows:
            success, source_time = r["last_success_at"], r["last_source_time"]
            if success is not None and source_time is None:
                overrides[r["wallet_address"][-6:]] = UNVERIFIED
            elif success is not None and abs(
                (_aware(success) - _aware(source_time)).total_seconds()
            ) > skew:
                # Polling succeeds but Hyperliquid serves an old state.
                overrides[r["wallet_address"][-6:]] = CRITICAL
        return _class_result(policies[SOURCE_USER_FEED], subjects, now, skew,
                             reason_if_empty="no_monitored_wallets",
                             overrides=overrides)

    def reconciliation():
        rows = wallet_rows()
        subjects = {
            r["wallet_address"][-6:]: r["reconciliation_checked_at"] for r in rows
        }
        overrides = {
            r["wallet_address"][-6:]: CRITICAL
            for r in rows
            if r["reconciliation_status"] in ("MISMATCH", "UNAVAILABLE")
        }
        overrides.update({
            r["wallet_address"][-6:]: UNVERIFIED
            for r in rows
            if (r["reconciliation_status"] or "UNVERIFIED") == "UNVERIFIED"
        })
        return _class_result(policies[RECONCILIATION_JOB], subjects, now, skew,
                             reason_if_empty="no_monitored_wallets",
                             overrides=overrides)

    def asset_risk():
        row = connection.execute(text("""
            SELECT status, checked_at FROM critical_evidence_checks
            WHERE evidence_key = 'asset_risk'
        """)).mappings().first()
        subjects = {"asset_risk": row["checked_at"] if row else None}
        overrides = {}
        if row is not None and row["status"] != "AVAILABLE":
            overrides["asset_risk"] = CRITICAL
        return _class_result(policies[ASSET_RISK_DATA_FEED], subjects, now, skew,
                             reason_if_empty="asset_risk_producer_never_ran",
                             overrides=overrides)

    def user_account():
        return _class_result(policies[USER_ACCOUNT_FEED], {}, now, skew,
                             reason_if_empty="not_applicable_day_1")

    guarded(INFRASTRUCTURE_HEARTBEAT, heartbeat)
    guarded(MARKET_DATA_FEED, market)
    guarded(SOURCE_USER_FEED, source)
    guarded(RECONCILIATION_JOB, reconciliation)
    guarded(ASSET_RISK_DATA_FEED, asset_risk)
    guarded(USER_ACCOUNT_FEED, user_account)
    return result


def feed_class_summary(freshness: dict[str, dict]) -> dict[str, str]:
    return {
        feed_class: freshness.get(feed_class, {}).get("health_status", UNVERIFIED)
        for feed_class in FEED_CLASSES
    }
