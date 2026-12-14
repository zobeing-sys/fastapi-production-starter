"""
FomoCopy V1 - Day-1 critical evidence producers and readers.

Four critical evidence items gate Global Health HEALTHY:

- source_state:   per-wallet freshness of validated public Hyperliquid
                  snapshots (never inferred from the worker heartbeat).
- reconciliation: per-wallet proof that the durable baseline converged to
                  current verified Hyperliquid state.
- clock:          measured offset of the backend clock against Hyperliquid.
- asset_risk:     Asset Risk producer availability plus coverage and
                  evaluation freshness of every currently observed asset.

Producers persist raw measurements with timestamps. Readers recompute the
status at read time from those measurements, so evidence can never stay
VERIFIED after it ages out, and nothing is VERIFIED without a measurement.

OBSERVATION ONLY. NO TRADING. NO SIGNING. NO ORDERS.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, fields
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text

from app.core.reference_clock import reference_now

LOG = logging.getLogger("fomocopy.critical_evidence")

VERIFIED = "VERIFIED"
RISK_INCREASING_EVENTS = frozenset({"OPEN", "INCREASE", "REVERSAL"})
RISK_REDUCING_EVENTS = frozenset({"REDUCE", "FULL_CLOSE"})
MARKET_IDENTIFIER_PREFIX = "hyperliquid-perp:"
# Every feed listed here must be individually fresh before market_feed can
# be VERIFIED; a connected socket alone is not feed evidence.
REQUIRED_MARKET_FEEDS = ("hyperliquid_ws:allMids",)

# Wallets currently authorized for observation. Mirrors the position
# worker's monitoring_authorized_clauses(): consent is never inferred.
MONITORED_WALLETS_SQL = """
    SELECT DISTINCT lower(wallet_address) AS wallet_address
    FROM trader_watchlist
    WHERE status = 'ACTIVE'
      AND slot_number IS NOT NULL
      AND monitoring_authorized IS TRUE
      AND consent_granted_at IS NOT NULL
      AND consent_revoked_at IS NULL
"""


@dataclass(frozen=True)
class EvidenceThresholds:
    """Configurable freshness and tolerance thresholds (env overridable)."""

    source_state_stale_seconds: int = 60
    source_time_max_skew_seconds: int = 60
    reconciliation_gap_seconds: int = 60
    reconciliation_stale_seconds: int = 120
    clock_warning_ms: int = 500
    clock_critical_ms: int = 2000
    clock_max_rtt_ms: int = 3000
    clock_check_interval_seconds: int = 60
    clock_stale_seconds: int = 180
    asset_risk_check_interval_seconds: int = 60
    asset_risk_stale_seconds: int = 180
    asset_risk_evaluation_max_age_seconds: int = 86400
    asset_risk_category_max_age_seconds: int = 86400
    market_feed_stale_seconds: int = 45


def load_thresholds(environ: dict[str, str] | None = None) -> EvidenceThresholds:
    """Read FOMOCOPY_<FIELD> overrides; invalid values keep safe defaults."""
    env = os.environ if environ is None else environ
    values: dict[str, int] = {}
    for item in fields(EvidenceThresholds):
        raw = env.get(f"FOMOCOPY_{item.name.upper()}")
        if raw is None or not str(raw).strip():
            continue
        try:
            value = int(str(raw).strip())
        except ValueError:
            LOG.warning("Ignoring invalid evidence threshold %s", item.name)
            continue
        if value <= 0:
            LOG.warning("Ignoring non-positive evidence threshold %s", item.name)
            continue
        values[item.name] = value
    thresholds = EvidenceThresholds(**values)
    if thresholds.clock_warning_ms >= thresholds.clock_critical_ms:
        LOG.warning("Clock warning threshold must be below critical; using defaults")
        thresholds = EvidenceThresholds(
            **{
                **values,
                "clock_warning_ms": EvidenceThresholds.clock_warning_ms,
                "clock_critical_ms": EvidenceThresholds.clock_critical_ms,
            }
        )
    return thresholds


def utc_now() -> datetime:
    """Internal "now": PostgreSQL reference time (see app.core.reference_clock)."""
    return reference_now()


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _age_seconds(now: datetime, value: datetime | None) -> float | None:
    value = _aware(value)
    return None if value is None else (now - value).total_seconds()


def _iso(value: datetime | None) -> str | None:
    value = _aware(value)
    return value.isoformat() if value is not None else None


def market_identifier_for(asset: str) -> str:
    return f"{MARKET_IDENTIFIER_PREFIX}{asset}"


# ---------------------------------------------------------------------------
# Source-state producer writes (called by the authoritative position worker)
# ---------------------------------------------------------------------------


def record_source_failure(
    connection,
    *,
    wallet: str,
    reason: str,
    attempted_at: datetime | None = None,
) -> None:
    """Record a failed public observation; never refreshes freshness."""
    stamp = attempted_at or utc_now()
    connection.execute(
        text("""
            INSERT INTO wallet_source_evidence
                (wallet_address, last_attempt_at, last_failure_at,
                 last_failure_reason, consecutive_failures,
                 last_observation_status, updated_at)
            VALUES (:wallet, :stamp, :stamp, :reason, 1, 'FETCH_FAILED', :stamp)
            ON CONFLICT (wallet_address) DO UPDATE SET
                last_attempt_at = EXCLUDED.last_attempt_at,
                last_failure_at = EXCLUDED.last_failure_at,
                last_failure_reason = EXCLUDED.last_failure_reason,
                consecutive_failures =
                    wallet_source_evidence.consecutive_failures + 1,
                last_observation_status = 'FETCH_FAILED',
                updated_at = EXCLUDED.updated_at
        """),
        {"wallet": wallet.lower(), "stamp": stamp, "reason": reason[:500]},
    )


def record_source_observation(
    connection,
    *,
    wallet: str,
    trader_candidate_id,
    observed_at: datetime,
    source_time: datetime | None,
    observation_status: str,
    state_hash: str | None,
    persisted: bool,
) -> None:
    """Record a validated public snapshot.

    Only an accepted (not stale/duplicate) snapshot refreshes
    last_success_at; a REJECTED_STALE observation records the attempt only,
    so a replayed or out-of-order response can never make data look fresh.
    """
    accepted = observation_status != "REJECTED_STALE"
    connection.execute(
        text("""
            INSERT INTO wallet_source_evidence
                (wallet_address, trader_candidate_id, last_attempt_at,
                 last_success_at, last_source_time, last_persisted_at,
                 consecutive_failures, last_observation_status,
                 last_state_hash, updated_at)
            VALUES
                (:wallet, :candidate, :observed,
                 CASE WHEN CAST(:accepted AS boolean)
                      THEN CAST(:observed AS timestamptz) END,
                 CASE WHEN CAST(:accepted AS boolean)
                      THEN CAST(:source_time AS timestamptz) END,
                 CASE WHEN CAST(:persisted AS boolean)
                      THEN CAST(:observed AS timestamptz) END,
                 0, :status, :hash, :observed)
            ON CONFLICT (wallet_address) DO UPDATE SET
                trader_candidate_id = COALESCE(
                    EXCLUDED.trader_candidate_id,
                    wallet_source_evidence.trader_candidate_id),
                last_attempt_at = EXCLUDED.last_attempt_at,
                last_success_at = GREATEST(
                    wallet_source_evidence.last_success_at,
                    EXCLUDED.last_success_at),
                last_source_time = GREATEST(
                    wallet_source_evidence.last_source_time,
                    EXCLUDED.last_source_time),
                last_persisted_at = COALESCE(
                    EXCLUDED.last_persisted_at,
                    wallet_source_evidence.last_persisted_at),
                consecutive_failures = 0,
                last_observation_status = EXCLUDED.last_observation_status,
                last_state_hash = COALESCE(
                    EXCLUDED.last_state_hash,
                    wallet_source_evidence.last_state_hash),
                updated_at = EXCLUDED.updated_at
        """),
        {
            "wallet": wallet.lower(),
            "candidate": trader_candidate_id,
            "observed": observed_at,
            "source_time": source_time,
            "accepted": accepted,
            "persisted": persisted and accepted,
            "status": observation_status,
            "hash": state_hash if accepted else None,
        },
    )


def record_reconciliation(
    connection,
    *,
    wallet: str,
    status: str,
    method: str,
    detail: dict[str, Any],
    checked_at: datetime | None = None,
    operator_review: bool = False,
) -> str:
    """Persist a reconciliation outcome and return the effective status.

    MISMATCH is sticky: later successful checks are recorded under
    detail.latest_check, but only an explicit operator review clears it.
    """
    stamp = checked_at or utc_now()
    wallet = wallet.lower()
    connection.execute(
        text("""
            INSERT INTO wallet_source_evidence (wallet_address, updated_at)
            VALUES (:wallet, :stamp)
            ON CONFLICT (wallet_address) DO NOTHING
        """),
        {"wallet": wallet, "stamp": stamp},
    )
    row = connection.execute(
        text("""
            SELECT reconciliation_status, reconciliation_detail,
                   mismatch_detected_at
            FROM wallet_source_evidence
            WHERE wallet_address = :wallet
            FOR UPDATE
        """),
        {"wallet": wallet},
    ).mappings().one()
    previous = row["reconciliation_status"]
    check = {"status": status, "method": method, "checked_at": stamp.isoformat(),
             **detail}
    if previous == "MISMATCH" and status != "MISMATCH" and not operator_review:
        prior = row["reconciliation_detail"]
        prior = prior if isinstance(prior, dict) else {}
        stored_detail = {**prior, "latest_check": check}
        effective = "MISMATCH"
        mismatch_at = row["mismatch_detected_at"]
    else:
        stored_detail = check
        effective = status
        mismatch_at = (
            (row["mismatch_detected_at"] or stamp) if status == "MISMATCH" else None
        )
    connection.execute(
        text("""
            UPDATE wallet_source_evidence SET
                reconciliation_status = :status,
                reconciliation_method = :method,
                reconciliation_checked_at = :stamp,
                last_reconciled_at = CASE
                    WHEN CAST(:verified AS boolean)
                    THEN CAST(:stamp AS timestamptz)
                    ELSE last_reconciled_at END,
                mismatch_detected_at = CAST(:mismatch_at AS timestamptz),
                reconciliation_detail = CAST(:detail AS jsonb),
                updated_at = :stamp
            WHERE wallet_address = :wallet
        """),
        {
            "wallet": wallet,
            "status": effective,
            "method": method,
            "stamp": stamp,
            "verified": status == VERIFIED,
            "mismatch_at": mismatch_at,
            "detail": json.dumps(stored_detail, default=str),
        },
    )
    _sync_reconciliation_incident(connection, wallet, effective, check, stamp)
    return effective


RECONCILIATION_INCIDENT_SERVICE = "hyperliquid_info"


def reconciliation_unavailable_incident_type(wallet: str) -> str:
    return f"RECONCILIATION_UNAVAILABLE_{wallet.lower()}"


def _sync_reconciliation_incident(
    connection, wallet: str, status: str, check: dict, stamp: datetime
) -> None:
    """HIGH incident while missed transitions cannot be verified."""
    from app.services.service_incidents import (
        open_or_observe_incident,
        resolve_incident_by_key,
    )

    incident_type = reconciliation_unavailable_incident_type(wallet)
    if status == "UNAVAILABLE":
        open_or_observe_incident(
            connection,
            service=RECONCILIATION_INCIDENT_SERVICE,
            incident_type=incident_type,
            severity="HIGH",
            evidence={"wallet_suffix": wallet[-6:], **check},
            observed_at=stamp,
        )
    elif status == VERIFIED:
        resolve_incident_by_key(
            connection,
            incident_key=f"{RECONCILIATION_INCIDENT_SERVICE}:{incident_type}",
            evidence={"reconciliation": VERIFIED, "method": check.get("method")},
            resolved_at=stamp,
        )


# ---------------------------------------------------------------------------
# Readers (used by Global Health; recompute status at read time)
# ---------------------------------------------------------------------------


def _wallet_rows(connection) -> list[dict]:
    return [
        dict(row)
        for row in connection.execute(
            text(f"""
                SELECT m.wallet_address, e.last_success_at, e.last_source_time,
                       e.last_failure_at, e.consecutive_failures,
                       e.last_observation_status, e.reconciliation_status,
                       e.reconciliation_method, e.reconciliation_checked_at,
                       e.last_reconciled_at, e.mismatch_detected_at
                FROM ({MONITORED_WALLETS_SQL}) m
                LEFT JOIN wallet_source_evidence e
                       ON e.wallet_address = m.wallet_address
                ORDER BY m.wallet_address
            """)
        ).mappings().all()
    ]


def classify_wallet_source(
    row: dict, now: datetime, thresholds: EvidenceThresholds
) -> str:
    """Per-wallet source-state status.

    Freshness comes only from the last accepted validated snapshot, so a
    quiet trader (no position changes) stays VERIFIED while snapshots keep
    arriving, and a wallet whose snapshots stopped becomes STALE.
    """
    success_age = _age_seconds(now, row.get("last_success_at"))
    if success_age is None:
        return "UNVERIFIED"
    if success_age < -thresholds.source_time_max_skew_seconds:
        return "UNVERIFIED"  # local evidence from the future: untrusted
    if success_age > thresholds.source_state_stale_seconds:
        return "STALE"
    source_time = _aware(row.get("last_source_time"))
    if source_time is None:
        return "UNVERIFIED"
    skew = abs((_aware(row["last_success_at"]) - source_time).total_seconds())
    if skew > thresholds.source_time_max_skew_seconds:
        return "STALE"  # Hyperliquid served an old state
    return VERIFIED


def classify_wallet_reconciliation(
    row: dict, now: datetime, thresholds: EvidenceThresholds
) -> str:
    status = row.get("reconciliation_status") or "UNVERIFIED"
    if status in {"MISMATCH", "UNAVAILABLE", "UNVERIFIED"}:
        return status
    age = _age_seconds(now, row.get("reconciliation_checked_at"))
    if age is None or age < -thresholds.source_time_max_skew_seconds:
        return "UNVERIFIED"
    if age > thresholds.reconciliation_stale_seconds:
        return "STALE"
    return VERIFIED


def _aggregate(statuses: dict[str, str], priority: tuple[str, ...]) -> str:
    if not statuses:
        return "UNVERIFIED"
    values = set(statuses.values())
    for candidate in priority:
        if candidate in values:
            return candidate
    return VERIFIED if values == {VERIFIED} else "UNVERIFIED"


def wallet_evidence(
    connection, now: datetime, thresholds: EvidenceThresholds
) -> tuple[dict, dict]:
    """Return (source_state, reconciliation) evidence for monitored wallets."""
    rows = _wallet_rows(connection)
    source = {}
    reconciliation = {}
    for row in rows:
        source[row["wallet_address"]] = classify_wallet_source(row, now, thresholds)
        reconciliation[row["wallet_address"]] = classify_wallet_reconciliation(
            row, now, thresholds
        )
    successes = [
        _aware(row["last_success_at"]) for row in rows if row["last_success_at"]
    ]
    source_status = _aggregate(source, ("STALE", "UNVERIFIED"))
    reconciliation_status = _aggregate(
        reconciliation, ("MISMATCH", "UNAVAILABLE", "STALE", "UNVERIFIED")
    )
    source_evidence = {
        "status": source_status,
        "monitored_wallets": len(rows),
        "verified_wallets": sum(1 for v in source.values() if v == VERIFIED),
        "stale_wallets": sum(1 for v in source.values() if v == "STALE"),
        "unverified_wallets": sum(1 for v in source.values() if v == "UNVERIFIED"),
        "wallets": {wallet[-6:]: status for wallet, status in source.items()},
        "oldest_success_at": _iso(min(successes)) if successes else None,
        "stale_after_seconds": thresholds.source_state_stale_seconds,
        "reason": "no_monitored_wallets" if not rows else None,
    }
    global_mismatches = connection.execute(
        text("""
            SELECT count(*) FROM wallet_source_evidence
            WHERE reconciliation_status = 'MISMATCH'
        """)
    ).scalar_one()
    checked = [
        _aware(row["reconciliation_checked_at"])
        for row in rows
        if row["reconciliation_checked_at"]
    ]
    reconciliation_evidence = {
        "status": reconciliation_status,
        "monitored_wallets": len(rows),
        "verified_wallets": sum(
            1 for v in reconciliation.values() if v == VERIFIED
        ),
        "wallets": {
            wallet[-6:]: status for wallet, status in reconciliation.items()
        },
        "unresolved_mismatches": global_mismatches,
        "oldest_check_at": _iso(min(checked)) if checked else None,
        "stale_after_seconds": thresholds.reconciliation_stale_seconds,
        "reason": "no_monitored_wallets" if not rows else None,
    }
    if global_mismatches and reconciliation_status != "MISMATCH":
        # A mismatch on a wallet no longer monitored still needs review.
        reconciliation_evidence["status"] = "MISMATCH"
    return source_evidence, reconciliation_evidence


def _check_row(connection, key: str) -> dict | None:
    row = connection.execute(
        text("""
            SELECT status, producer, checked_at, last_success_at, measurement
            FROM critical_evidence_checks WHERE evidence_key = :key
        """),
        {"key": key},
    ).mappings().first()
    return dict(row) if row is not None else None


def clock_evidence(
    connection, now: datetime, thresholds: EvidenceThresholds
) -> dict:
    """Clock health from the last persisted measurement; never assumed."""
    row = _check_row(connection, "clock")
    if row is None:
        return {"status": "UNVERIFIED", "reason": "no_clock_measurement"}
    age = _age_seconds(now, row["checked_at"])
    measurement = row["measurement"] if isinstance(row["measurement"], dict) else {}
    evidence = {
        "checked_at": _iso(row["checked_at"]),
        "last_success_at": _iso(row["last_success_at"]),
        "check_age_seconds": age,
        "offset_ms": measurement.get("offset_ms"),
        "uncertainty_ms": measurement.get("uncertainty_ms"),
        "source": measurement.get("source"),
        "warning_ms": thresholds.clock_warning_ms,
        "critical_ms": thresholds.clock_critical_ms,
    }
    if age is None or age < -thresholds.source_time_max_skew_seconds:
        return {**evidence, "status": "UNVERIFIED", "reason": "invalid_check_time"}
    if age > thresholds.clock_stale_seconds:
        return {**evidence, "status": "STALE", "reason": "clock_check_stale"}
    status = row["status"]
    if status not in {VERIFIED, "WARNING", "CRITICAL", "UNAVAILABLE"}:
        status = "UNVERIFIED"
    return {**evidence, "status": status}


def market_feed_evidence(
    connection, now: datetime, thresholds: EvidenceThresholds
) -> dict:
    """Per-feed freshness from market_feed_freshness; never inferred."""
    rows = {
        row["feed_key"]: dict(row)
        for row in connection.execute(
            text("""
                SELECT feed_key, socket_state, last_message_at, message_count,
                       last_published_at
                FROM market_feed_freshness
                WHERE feed_key = ANY(:keys)
            """),
            {"keys": list(REQUIRED_MARKET_FEEDS)},
        ).mappings().all()
    }
    feeds: dict[str, dict] = {}
    limit = thresholds.market_feed_stale_seconds
    for key in REQUIRED_MARKET_FEEDS:
        row = rows.get(key)
        if row is None:
            feeds[key] = {"status": "UNVERIFIED", "reason": "no_feed_evidence"}
            continue
        message_age = _age_seconds(now, row["last_message_at"])
        published_age = _age_seconds(now, row["last_published_at"])
        detail = {
            "last_message_at": _iso(row["last_message_at"]),
            "message_age_seconds": message_age,
            "producer_age_seconds": published_age,
            "message_count": row["message_count"],
            "socket_state": row["socket_state"],
        }
        skew = thresholds.source_time_max_skew_seconds
        if message_age is None or message_age < -skew:
            status = "UNVERIFIED"
        elif published_age is None or published_age < -skew or published_age > limit:
            status = "STALE"  # the producer itself stopped publishing
        elif message_age > limit:
            status = "STALE"  # connected, but this feed went silent
        elif row["socket_state"] != "CONNECTED":
            status = "DEGRADED"
        else:
            status = VERIFIED
        feeds[key] = {**detail, "status": status}
    status = _aggregate(
        {key: value["status"] for key, value in feeds.items()},
        ("STALE", "DEGRADED", "UNVERIFIED"),
    )
    return {"status": status, "feeds": feeds, "stale_after_seconds": limit}


def asset_risk_evidence(
    connection,
    now: datetime,
    thresholds: EvidenceThresholds,
    *,
    source_state_status: str,
) -> dict:
    """Asset Risk SERVICE evidence for Global Health (Master §56).

    status is VERIFIED when the Asset Risk producer (registration plus the
    read-only market evidence pass) ran successfully and recently. It does
    NOT say that any asset is safe: per-asset coverage is reported below for
    visibility only (risk_approval NOT_GRANTED_BY_HEALTH), and every
    risk-increasing action is decided per asset by the Asset Risk gate
    (asset_risk_gate), which requires LIVE_AUTHORIZED, a reviewed RISK_NORMAL
    certification and fresh passing critical evidence.
    """
    from app.models.asset_registry import RISK_CATEGORIES
    from app.services.asset_risk_policy import (
        CERTIFIED_COVERAGE_STATUSES,
        CRITICAL_COVERAGE_CATEGORIES,
        RISK_POLICY_VERSION,
    )

    row = _check_row(connection, "asset_risk")
    if row is None:
        return {"status": "NOT_AVAILABLE", "service_status": "NOT_AVAILABLE",
                "reason": "asset_risk_producer_never_ran"}
    age = _age_seconds(now, row["checked_at"])
    measurement = row.get("measurement") if hasattr(row, "get") else None
    if row["status"] != "AVAILABLE":
        return {"status": "UNAVAILABLE", "service_status": "UNAVAILABLE",
                "checked_at": _iso(row["checked_at"]),
                "measurement": measurement if isinstance(measurement, dict) else {}}
    if age is None or age < -thresholds.source_time_max_skew_seconds or (
        age > thresholds.asset_risk_stale_seconds
    ):
        return {"status": "STALE", "service_status": "STALE",
                "checked_at": _iso(row["checked_at"])}

    assets = connection.execute(
        text(f"""
            SELECT DISTINCT s.asset, a.id AS registry_id, a.risk_state,
                   a.risk_coverage ->> 'status' AS coverage_status
            FROM trader_position_snapshots s
            JOIN ({MONITORED_WALLETS_SQL}) m
              ON m.wallet_address = lower(s.wallet_address)
            LEFT JOIN asset_registry a
              ON a.market_identifier = :prefix || s.asset
            ORDER BY s.asset
        """),
        {"prefix": MARKET_IDENTIFIER_PREFIX},
    ).mappings().all()
    registry_ids = [a["registry_id"] for a in assets if a["registry_id"]]
    coverage_rows = connection.execute(
        text("""
            SELECT asset_registry_id, risk_category, status, verified_at,
                   expires_at
            FROM asset_risk_category_coverage
            WHERE asset_registry_id = ANY(:ids)
        """),
        {"ids": registry_ids},
    ).mappings().all()
    by_asset: dict = {}
    for cov in coverage_rows:
        by_asset.setdefault(cov["asset_registry_id"], {})[cov["risk_category"]] = cov

    def category_status(cov) -> str:
        if cov is None:
            return "MISSING"
        if cov["status"] != VERIFIED:
            return cov["status"]
        verified_age = _age_seconds(now, cov["verified_at"])
        expires = _aware(cov["expires_at"])
        if (
            verified_age is None
            or verified_age < -thresholds.source_time_max_skew_seconds
            or expires is None
            or expires <= now
            or verified_age > thresholds.asset_risk_category_max_age_seconds
        ):
            return "STALE"
        return VERIFIED

    per_category = {
        category: {"VERIFIED": 0, "STALE": 0, "NOT_CONFIGURED": 0,
                   "NOT_AVAILABLE": 0, "FAILED": 0, "MISSING": 0}
        for category in RISK_CATEGORIES
    }
    observed = len(assets)
    registered = unknown = blocked = critical_covered = incomplete_normal = 0
    risk_states: dict[str, int] = {}
    for asset in assets:
        if asset["registry_id"] is None:
            continue
        registered += 1
        categories = by_asset.get(asset["registry_id"], {})
        critical_ok = True
        for category in RISK_CATEGORIES:
            status = category_status(categories.get(category))
            per_category[category][status] = per_category[category].get(status, 0) + 1
            if category in CRITICAL_COVERAGE_CATEGORIES:
                critical_ok = critical_ok and status == VERIFIED
        state = asset["risk_state"] or "RISK_UNKNOWN"
        risk_states[state] = risk_states.get(state, 0) + 1
        if state == "RISK_UNKNOWN":
            unknown += 1
        if state == "RISK_NORMAL" and asset["coverage_status"] not in (
            CERTIFIED_COVERAGE_STATUSES
        ):
            incomplete_normal += 1
        if critical_ok:
            critical_covered += 1
        if state == "RISK_BLOCKED":
            blocked += 1

    if observed == 0:
        basis = ("NO_OPEN_POSITIONS_SOURCE_VERIFIED" if source_state_status == VERIFIED
                 else "NO_OBSERVED_ASSETS_SOURCE_UNVERIFIED")
    else:
        basis = "PER_ASSET_GATE_REQUIRED"
    return {
        "status": VERIFIED,
        "service_status": "AVAILABLE",
        "status_basis": "ASSET_RISK_SERVICE_AVAILABLE_AND_FRESH",
        "checked_at": _iso(row["checked_at"]),
        "producer_age_seconds": age,
        "policy_version": RISK_POLICY_VERSION,
        "producer_measurement": measurement if isinstance(measurement, dict) else {},
        "observed_assets": observed,
        "registered_assets": registered,
        "unregistered_assets": observed - registered,
        "risk_unknown_assets": unknown,
        "blocked_assets": blocked,
        "risk_states": risk_states,
        "critical_coverage_verified_assets": critical_covered,
        "normal_without_certified_coverage": incomplete_normal,
        "critical_categories": list(CRITICAL_COVERAGE_CATEGORIES),
        "categories_total": len(RISK_CATEGORIES),
        "per_category": per_category,
        "coverage_basis": basis,
        "risk_approval": "NOT_GRANTED_BY_HEALTH",
        "asset_safety_implied": False,
    }


def collect_critical_evidence(
    connection,
    *,
    now: datetime | None = None,
    thresholds: EvidenceThresholds | None = None,
) -> dict[str, dict]:
    """Compute the four producer-backed evidence items, failing closed.

    Each read runs in its own savepoint: a missing table or failed query
    marks that item UNVERIFIED / NOT_AVAILABLE without poisoning the
    caller's transaction or other evidence.
    """
    now = now or utc_now()
    thresholds = thresholds or load_thresholds()
    result: dict[str, dict] = {}

    def guarded(name: str, fallback: str, fn):
        try:
            with connection.begin_nested():
                result[name] = fn()
        except Exception as exc:
            LOG.warning("Critical evidence %s unavailable: %s", name,
                        type(exc).__name__)
            result[name] = {"status": fallback, "reason": "evidence_read_failed"}

    def wallets():
        source, reconciliation = wallet_evidence(connection, now, thresholds)
        result["reconciliation"] = reconciliation
        return source

    guarded("source_state", "UNVERIFIED", wallets)
    result.setdefault(
        "reconciliation", {"status": "UNVERIFIED", "reason": "evidence_read_failed"}
    )
    guarded("clock", "UNVERIFIED", lambda: clock_evidence(connection, now, thresholds))
    guarded(
        "market_feeds",
        "UNVERIFIED",
        lambda: market_feed_evidence(connection, now, thresholds),
    )
    guarded(
        "asset_risk",
        "NOT_AVAILABLE",
        lambda: asset_risk_evidence(
            connection, now, thresholds,
            source_state_status=result["source_state"]["status"],
        ),
    )
    return result


# ---------------------------------------------------------------------------
# New-risk gate (no execution exists; this is the contract later prompts use)
# ---------------------------------------------------------------------------


def copy_risk_gate(
    connection,
    *,
    wallet: str,
    event_type: str,
    raw_evidence: dict | None = None,
    now: datetime | None = None,
    thresholds: EvidenceThresholds | None = None,
) -> dict:
    """Decide whether an observed event may ever add copy risk.

    Risk-reducing lifecycle events (REDUCE, FULL_CLOSE) are never blocked by
    evidence gaps. Risk-increasing events require VERIFIED source state,
    reconciliation and clock evidence for this wallet, and are always
    blocked when they came from historical replay. Execution stays DISABLED.
    """
    now = now or utc_now()
    thresholds = thresholds or load_thresholds()
    base = {"execution": "DISABLED", "trading": "disabled", "event_type": event_type}
    if event_type in RISK_REDUCING_EVENTS:
        return {**base, "decision": "RISK_REDUCING_ALLOWED", "new_risk": False,
                "reasons": []}
    reasons: list[str] = []
    if event_type not in RISK_INCREASING_EVENTS:
        reasons.append("unknown_event_type")
    policy = (raw_evidence or {}).get("replay_policy")
    if policy is not None and policy != "LIVE_OBSERVATION":
        reasons.append(f"replay_policy:{policy}")
    row = connection.execute(
        text("""
            SELECT wallet_address, last_success_at, last_source_time,
                   reconciliation_status, reconciliation_checked_at
            FROM wallet_source_evidence WHERE wallet_address = :wallet
        """),
        {"wallet": wallet.lower()},
    ).mappings().first()
    if row is None:
        reasons.append("source_state:UNVERIFIED")
        reasons.append("reconciliation:UNVERIFIED")
    else:
        source = classify_wallet_source(dict(row), now, thresholds)
        recon = classify_wallet_reconciliation(dict(row), now, thresholds)
        if source != VERIFIED:
            reasons.append(f"source_state:{source}")
        if recon != VERIFIED:
            reasons.append(f"reconciliation:{recon}")
    clock = clock_evidence(connection, now, thresholds)["status"]
    if clock != VERIFIED:
        reasons.append(f"clock:{clock}")
    return {
        **base,
        "decision": "NEW_RISK_BLOCKED" if reasons else "NEW_RISK_EVIDENCE_OK",
        "new_risk": not reasons,
        "reasons": reasons,
    }
