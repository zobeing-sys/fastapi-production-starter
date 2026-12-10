"""
FomoCopy V1 - Reviewed Asset Risk certification and elevated-risk review.

RISK_NORMAL is reachable only through certify_risk_normal(): an explicit
certification by a named reviewer, which reads the PERSISTED evidence (never
caller-supplied inputs) and refuses unless

- the asset is RISK_UNKNOWN or RISK_NORMAL (elevated risk first needs
  review_elevated_risk, which can only lower it to RISK_UNKNOWN);
- the latest evidence snapshot was produced under the current policy
  version, has not expired, and every critical check PASSED;
- every critical coverage category is VERIFIED and unexpired;
- no unresolved non-INFO risk event exists.

Non-critical categories stay visible with their actual coverage: when any
lacks evidence the certification records RISK_COVERAGE_INCOMPLETE and
coverage level PARTIALLY_SUPPORTED. Certifications expire
(certification_ttl_seconds) and the evidence producer lapses them to
RISK_UNKNOWN. Authorization is never read for a decision and never written.

Every transition writes an AssetRiskEvent (previous/new state) and an
audit_events record, in the caller's transaction. Nothing here commits.

NO TRADING. NO SIGNING. NO ORDERS.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select, text

from app.models.asset_registry import RISK_CATEGORIES, AssetRegistry
from app.models.asset_risk_event import AssetRiskEvent
from app.services.asset_risk_coverage import audit_asset_event
from app.services.asset_risk_policy import (
    COVERAGE_VOCABULARY,
    CRITICAL_CHECK_NAMES,
    CRITICAL_COVERAGE_CATEGORIES,
    CRITICAL_COVERAGE_VERIFIED,
    NON_CRITICAL_CATEGORIES,
    PASS,
    RISK_COVERAGE_INCOMPLETE,
    RISK_POLICY_VERSION,
    AssetRiskPolicy,
    coverage_level,
    load_policy,
)

CERTIFICATION_CATEGORY = "RISK_COVERAGE_VERIFIED"
REVIEW_CATEGORY = "RISK_REVIEW"
UNRESOLVED_REVIEW_STATES = ("OPEN", "ACKNOWLEDGED", "REQUIRES_REVIEW")
CERTIFIABLE_FROM = frozenset({"RISK_UNKNOWN", "RISK_NORMAL"})
ELEVATED = frozenset({"RISK_CAUTION", "RISK_HIGH", "RISK_BLOCKED"})
REVIEW_DECISIONS = ("ACKNOWLEDGE", "RESOLVE_TO_UNKNOWN")


class RiskCertificationRefused(ValueError):
    """RISK_NORMAL certification preconditions were not met."""


class RiskReviewRefused(ValueError):
    """An elevated-risk review could not be applied."""


def _aware(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _now(value: datetime | None) -> datetime:
    value = value or datetime.now(UTC)
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Timezone-aware timestamp required")
    return value.astimezone(UTC)


def critical_evidence_status(
    connection, asset_id, now: datetime, policy: AssetRiskPolicy | None = None,
) -> dict:
    """Current critical evidence for one asset, recomputed at read time.

    Works with a Session or a Connection. `missing` lists every reason the
    critical evidence is not sufficient; an empty list means sufficient.
    """
    policy = policy or load_policy()
    snapshot = connection.execute(text("""
        SELECT id, policy_version, source, source_time, collected_at,
               expires_at, outcome, checks
        FROM asset_risk_evidence_snapshots
        WHERE asset_registry_id = :asset
        ORDER BY collected_at DESC, id DESC
        LIMIT 1
    """), {"asset": asset_id}).mappings().first()
    rows = connection.execute(text("""
        SELECT risk_category, status, source, source_reference, verified_at,
               expires_at
        FROM asset_risk_category_coverage
        WHERE asset_registry_id = :asset
    """), {"asset": asset_id}).mappings().all()
    by_category = {r["risk_category"]: dict(r) for r in rows}

    def status_of(category: str) -> str:
        row = by_category.get(category)
        if row is None:
            return "MISSING"
        if row["status"] != "VERIFIED":
            return row["status"]
        expires = _aware(row["expires_at"])
        verified = _aware(row["verified_at"])
        if (
            expires is None or verified is None or expires <= now
            or (verified - now).total_seconds() > policy.source_time_max_skew_seconds
        ):
            return "STALE"
        return "VERIFIED"

    statuses = {c: status_of(c) for c in RISK_CATEGORIES}
    missing: list[str] = []
    checks: dict = {}
    if snapshot is None:
        missing.append("evidence_snapshot:none")
    else:
        checks = snapshot["checks"] or {}
        if snapshot["policy_version"] != RISK_POLICY_VERSION:
            missing.append(f"evidence_snapshot:policy_version:{snapshot['policy_version']}")
        if _aware(snapshot["expires_at"]) <= now:
            missing.append("evidence_snapshot:expired")
        for name in CRITICAL_CHECK_NAMES:
            outcome = (checks.get(name) or {}).get("outcome", "MISSING")
            if outcome != PASS:
                missing.append(f"check:{name}:{outcome}")
    for category in CRITICAL_COVERAGE_CATEGORIES:
        if statuses[category] != "VERIFIED":
            missing.append(f"coverage:{category}:{statuses[category]}")
    level = coverage_level(statuses)
    incomplete = any(statuses[c] != "VERIFIED" for c in RISK_CATEGORIES)
    return {
        "sufficient": not missing,
        "missing": missing,
        "snapshot": None if snapshot is None else {
            "id": snapshot["id"],
            "policy_version": snapshot["policy_version"],
            "source": snapshot["source"],
            "source_time": _iso(snapshot["source_time"]),
            "collected_at": _iso(snapshot["collected_at"]),
            "expires_at": _iso(snapshot["expires_at"]),
            "outcome": snapshot["outcome"],
        },
        "checks": checks,
        "category_status": statuses,
        "coverage": {c: COVERAGE_VOCABULARY.get(s, "NOT_CONFIGURED")
                     for c, s in statuses.items()},
        "coverage_level": level,
        "risk_coverage_incomplete": incomplete,
        "flags": [RISK_COVERAGE_INCOMPLETE] if incomplete else [],
        "critical_categories": list(CRITICAL_COVERAGE_CATEGORIES),
        "policy_version": RISK_POLICY_VERSION,
        "fully_screened": False,
    }


def _iso(value) -> str | None:
    value = _aware(value)
    return value.isoformat() if value else None


def _unresolved(session, asset_id) -> list[AssetRiskEvent]:
    return list(session.execute(
        select(AssetRiskEvent)
        .where(AssetRiskEvent.asset_registry_id == asset_id)
        .where(AssetRiskEvent.severity != "INFO")
        .where(AssetRiskEvent.review_status.in_(UNRESOLVED_REVIEW_STATES))
        .order_by(AssetRiskEvent.observed_at)
    ).scalars())


def _require_reviewer(reviewed_by: str, note: str) -> tuple[str, str]:
    if not isinstance(reviewed_by, str) or not reviewed_by.strip():
        raise ValueError("A named reviewer is required")
    if not isinstance(note, str) or not note.strip():
        raise ValueError("A review note is required")
    return reviewed_by.strip()[:200], note.strip()[:1900]


def certify_risk_normal(
    session,
    *,
    asset: AssetRegistry,
    reviewed_by: str,
    review_note: str,
    now: datetime | None = None,
    policy: AssetRiskPolicy | None = None,
) -> AssetRiskEvent:
    """Reviewed RISK_NORMAL certification from persisted, current evidence."""
    from app.services.asset_risk_service import event_fingerprint, lock_asset_row

    reviewer, note = _require_reviewer(reviewed_by, review_note)
    policy = policy or load_policy()
    now = _now(now)
    if asset.id is None:
        raise ValueError("Persisted asset required")

    lock_asset_row(session, asset)
    authorization_before = asset.authorization_state
    current = asset.risk_state or "RISK_UNKNOWN"
    if current not in CERTIFIABLE_FROM:
        raise RiskCertificationRefused(f"Cannot certify RISK_NORMAL from {current}")

    evidence = critical_evidence_status(session, asset.id, now, policy)
    if not evidence["sufficient"]:
        raise RiskCertificationRefused(
            "Critical risk evidence missing or not current: "
            + ", ".join(evidence["missing"])
        )
    if _unresolved(session, asset.id):
        raise RiskCertificationRefused("Unresolved risk warnings exist for this asset")

    snapshot = evidence["snapshot"]
    reference = f"asset_risk_evidence_snapshots:{snapshot['id']}"
    source = f"review:{reviewer}"
    fingerprint = event_fingerprint(str(asset.id), CERTIFICATION_CATEGORY, source,
                                    reference, now)
    event = AssetRiskEvent(
        asset_registry_id=asset.id, asset=asset.asset_symbol,
        risk_category=CERTIFICATION_CATEGORY, severity="INFO", source=source,
        source_reference=reference, observed_at=now, evidence_summary=note,
        previous_risk_state=current, new_risk_state="RISK_NORMAL",
        review_status="RESOLVED", event_fingerprint=fingerprint,
    )
    with session.begin_nested():
        session.add(event)
        session.flush()

    expires = now + timedelta(seconds=policy.certification_ttl_seconds)
    asset.risk_state = "RISK_NORMAL"
    asset.risk_policy_version = RISK_POLICY_VERSION
    asset.risk_coverage = {
        "status": CRITICAL_COVERAGE_VERIFIED,
        "coverage_level": evidence["coverage_level"],
        "risk_coverage_incomplete": evidence["risk_coverage_incomplete"],
        "flags": evidence["flags"],
        "critical_categories": {c: evidence["coverage"][c]
                                for c in CRITICAL_COVERAGE_CATEGORIES},
        "non_critical_categories": {c: evidence["coverage"][c]
                                    for c in NON_CRITICAL_CATEGORIES},
        "evidence_snapshot": snapshot,
        "policy_version": RISK_POLICY_VERSION,
        "reviewed_by": reviewer,
        "certified_at": now.isoformat(),
        "certification_expires_at": expires.isoformat(),
        "certification_event_fingerprint": fingerprint,
        "fully_screened": False,
        "missing_evidence": [],
    }
    asset.last_risk_evaluated_at = now
    asset.risk_recheck_at = expires
    session.flush()
    if asset.authorization_state != authorization_before:
        raise RuntimeError("Authorization changed during risk certification")
    audit_asset_event(
        session, action="asset_risk_certified_normal", asset_id=asset.id,
        before={"risk_state": current},
        after={
            "risk_state": "RISK_NORMAL",
            "risk_coverage_status": CRITICAL_COVERAGE_VERIFIED,
            "coverage_level": evidence["coverage_level"],
            "risk_coverage_incomplete": evidence["risk_coverage_incomplete"],
            "evidence_snapshot_id": snapshot["id"],
            "policy_version": RISK_POLICY_VERSION,
            "reviewed_by": reviewer,
            "certified_at": now.isoformat(),
            "risk_recheck_at": expires.isoformat(),
            "event_fingerprint": fingerprint,
            "authorization_state": asset.authorization_state,
            "authorization_unchanged": True,
        },
        actor_id=reviewer,
    )
    return event


def review_elevated_risk(
    session,
    *,
    asset: AssetRegistry,
    reviewed_by: str,
    decision: str,
    note: str,
    now: datetime | None = None,
    policy: AssetRiskPolicy | None = None,
) -> dict:
    """Controlled review of RISK_CAUTION / RISK_HIGH / RISK_BLOCKED.

    ACKNOWLEDGE:        unresolved events become ACKNOWLEDGED (still
                        unresolved; no state change).
    RESOLVE_TO_UNKNOWN: unresolved events become RESOLVED and the asset
                        returns to RISK_UNKNOWN (never RISK_NORMAL). Refused
                        while the current evidence still shows a failing
                        market check for a category being resolved, or while
                        market evidence is missing/expired. Categories with
                        no configured producer (e.g. external security
                        warnings) are resolved on the reviewer's note and
                        recorded as such.
    """
    from app.services.asset_risk_service import event_fingerprint, lock_asset_row

    reviewer, note = _require_reviewer(reviewed_by, note)
    if decision not in REVIEW_DECISIONS:
        raise ValueError(f"Unknown review decision: {decision}")
    policy = policy or load_policy()
    now = _now(now)
    lock_asset_row(session, asset)
    authorization_before = asset.authorization_state
    current = asset.risk_state or "RISK_UNKNOWN"
    events = _unresolved(session, asset.id)
    if current not in ELEVATED and not events:
        raise RiskReviewRefused(f"Nothing to review: {current} with no open events")

    if decision == "ACKNOWLEDGE":
        acknowledged = [e for e in events if e.review_status == "OPEN"]
        for e in acknowledged:
            e.review_status = "ACKNOWLEDGED"
        session.flush()
        audit_asset_event(
            session, action="asset_risk_review_acknowledged", asset_id=asset.id,
            before={"risk_state": current},
            after={"risk_state": current, "reviewed_by": reviewer, "note": note,
                   "acknowledged_events": [str(e.id) for e in acknowledged]},
            actor_id=reviewer)
        return {"decision": decision, "risk_state": current,
                "acknowledged": len(acknowledged)}

    evidence = critical_evidence_status(session, asset.id, now, policy)
    snapshot = evidence["snapshot"]
    stale = [m for m in evidence["missing"] if m.startswith("evidence_snapshot:")]
    if snapshot is None or stale:
        raise RiskReviewRefused(
            "Current market evidence is required to resolve elevated risk: "
            + ", ".join(stale)
        )
    from app.services.asset_risk_policy import CRITICAL_CHECKS

    still_failing = sorted({
        c.category for c in CRITICAL_CHECKS
        if (evidence["checks"].get(c.name) or {}).get("outcome") != PASS
        and any(e.risk_category == c.category for e in events)
    })
    if still_failing:
        raise RiskReviewRefused(
            "Current evidence still fails for: " + ", ".join(still_failing))
    unverifiable = sorted({e.risk_category for e in events
                           if e.risk_category not in CRITICAL_COVERAGE_CATEGORIES})
    for e in events:
        e.review_status = "RESOLVED"
    reference = f"asset_risk_evidence_snapshots:{snapshot['id']}"
    source = f"review:{reviewer}"
    session.add(AssetRiskEvent(
        asset_registry_id=asset.id, asset=asset.asset_symbol,
        risk_category=REVIEW_CATEGORY, severity="INFO", source=source,
        source_reference=reference, observed_at=now, evidence_summary=note,
        previous_risk_state=current, new_risk_state="RISK_UNKNOWN",
        review_status="RESOLVED",
        event_fingerprint=event_fingerprint(str(asset.id), REVIEW_CATEGORY, source,
                                            reference, now),
    ))
    before_categories = list(asset.risk_categories or [])
    asset.risk_state = "RISK_UNKNOWN"
    asset.risk_categories = []
    asset.risk_coverage = {"status": RISK_COVERAGE_INCOMPLETE, "inputs": {},
                           "missing_evidence": ["reviewed_certification"],
                           "reviewed_at": now.isoformat(), "reviewed_by": reviewer}
    session.flush()
    if asset.authorization_state != authorization_before:
        raise RuntimeError("Authorization changed during risk review")
    audit_asset_event(
        session, action="asset_risk_review_resolved", asset_id=asset.id,
        before={"risk_state": current, "risk_categories": before_categories},
        after={"risk_state": "RISK_UNKNOWN", "reviewed_by": reviewer, "note": note,
               "resolved_events": [str(e.id) for e in events],
               "resolved_without_market_evidence": unverifiable,
               "evidence_snapshot_id": snapshot["id"],
               "authorization_state": asset.authorization_state,
               "authorization_unchanged": True},
        actor_id=reviewer)
    return {"decision": decision, "risk_state": "RISK_UNKNOWN",
            "resolved": len(events), "resolved_without_market_evidence": unverifiable}
