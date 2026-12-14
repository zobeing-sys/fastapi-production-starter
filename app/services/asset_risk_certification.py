"""
FomoCopy V1 - Signed, reviewed Asset Risk certification and elevated-risk review.

The ONLY way to change risk through review is submit_signed_review(): a
request signed with an allowlisted reviewer's Ed25519 key (see
asset_risk_reviewers). The server never trusts the caller for:

- the clock: every time comes from the database (clock_timestamp());
- the policy: thresholds and TTLs come from the server's load_policy(), and
  the signed policy_version must be the server's current version;
- evidence provenance: the signed snapshot must be the asset's latest
  snapshot, produced by the authoritative collector (producer + source), its
  stored content hash must match both the recomputed hash and the signed
  hash, and every critical check is recomputed from the stored raw provider
  inputs with the server policy and must PASS.

CERTIFY_RISK_NORMAL additionally requires RISK_UNKNOWN or RISK_NORMAL, fresh
VERIFIED coverage for every critical category, and no unresolved warning
(any non-INFO event, and any event in a hard-flag category). The approval
scope must be approved for the policy version (Mainnet approval is FALSE by
default). RESOLVE_TO_UNKNOWN can only lower elevated risk to RISK_UNKNOWN.

Authorization is never read for a decision and never written. Every accepted
decision is appended to the hash-chained asset_risk_certifications table and
mirrored in asset_risk_events and audit_events (append-only, DB-enforced).

NO TRADING. NO ORDERS.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select, text

from app.models.asset_registry import RISK_CATEGORIES, AssetRegistry
from app.models.asset_risk_event import AssetRiskEvent
from app.services.asset_risk_coverage import audit_asset_event
from app.services.asset_risk_policy import (
    COVERAGE_VOCABULARY,
    CRITICAL_CHECK_NAMES,
    CRITICAL_CHECKS,
    CRITICAL_COVERAGE_CATEGORIES,
    CRITICAL_COVERAGE_VERIFIED,
    EVIDENCE_SOURCE,
    NON_CRITICAL_CATEGORIES,
    PASS,
    RISK_COVERAGE_INCOMPLETE,
    RISK_POLICY_VERSION,
    AssetRiskPolicy,
    coverage_level,
    load_policy,
    policy_approved_for,
)
from app.services.asset_risk_reviewers import (
    ReviewRejected,
    ReviewRequest,
    append_decision_record,
    db_now,
    get_reviewer,
    verify_and_consume,
)

LOG = logging.getLogger("fomocopy.asset_risk_certification")

CERTIFICATION_CATEGORY = "RISK_COVERAGE_VERIFIED"
REVIEW_CATEGORY = "RISK_REVIEW"
UNRESOLVED_REVIEW_STATES = ("OPEN", "ACKNOWLEDGED", "REQUIRES_REVIEW")
CERTIFIABLE_FROM = frozenset({"RISK_UNKNOWN", "RISK_NORMAL"})
ELEVATED = frozenset({"RISK_CAUTION", "RISK_HIGH", "RISK_BLOCKED"})
REVIEW_DECISIONS = ("ACKNOWLEDGE_ELEVATED_RISK", "RESOLVE_TO_UNKNOWN")


class RiskCertificationRefused(ReviewRejected):
    """The signed request was authentic, but the risk preconditions failed."""

    def __init__(self, detail: str):
        super().__init__("certification_refused", detail, status=409)


class RiskReviewRefused(ReviewRejected):
    def __init__(self, detail: str):
        super().__init__("review_refused", detail, status=409)


def _aware(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _iso(value) -> str | None:
    value = _aware(value)
    return value.isoformat() if value else None


def hard_flag_categories() -> frozenset:
    from app.services.asset_risk_service import BLOCKING, HARD_FLAG_MIN_HIGH

    return frozenset(BLOCKING | HARD_FLAG_MIN_HIGH)


# ---------------------------------------------------------------------------
# Evidence (read time, provenance verified)
# ---------------------------------------------------------------------------


def latest_snapshot(connection, asset_id) -> dict | None:
    row = connection.execute(text("""
        SELECT id, asset_registry_id, policy_version, source, producer,
               source_time, collected_at, expires_at, outcome, checks,
               raw_inputs, content_sha256
        FROM asset_risk_evidence_snapshots
        WHERE asset_registry_id = :asset
        ORDER BY collected_at DESC, id DESC
        LIMIT 1
    """), {"asset": asset_id}).mappings().first()
    return dict(row) if row else None


def snapshot_provenance_problems(snapshot: dict, policy: AssetRiskPolicy) -> list[str]:
    """Why a snapshot cannot be trusted as passing collector evidence."""
    from app.services.asset_risk_market_evidence import (
        COLLECTOR_ID,
        recompute_checks_from_raw,
        snapshot_content_sha256,
    )

    problems: list[str] = []
    if snapshot["producer"] != COLLECTOR_ID or snapshot["source"] != EVIDENCE_SOURCE:
        return ["evidence_snapshot:not_from_collector"]
    if not snapshot["content_sha256"] or (
        snapshot_content_sha256(snapshot) != snapshot["content_sha256"]
    ):
        problems.append("evidence_snapshot:hash_mismatch")
    if snapshot["source_time"] is None:
        problems.append("evidence_source_time:missing")
    stored = snapshot["checks"] or {}
    recomputed = recompute_checks_from_raw(
        snapshot["raw_inputs"], _aware(snapshot["collected_at"]), policy)
    if recomputed is None:
        problems.append("evidence_snapshot:raw_inputs_unusable")
        return problems
    for name in CRITICAL_CHECK_NAMES:
        ours = (recomputed.get(name) or {}).get("outcome")
        theirs = (stored.get(name) or {}).get("outcome")
        if ours != theirs:
            problems.append(f"evidence_snapshot:recompute_mismatch:{name}")
        elif theirs != PASS:
            problems.append(f"check:{name}:{theirs or 'MISSING'}")
    return problems


def critical_evidence_status(
    connection, asset_id, now: datetime, policy: AssetRiskPolicy | None = None,
) -> dict:
    """Current critical evidence for one asset, recomputed at read time.

    Works with a Session or a Connection. `missing` lists every reason the
    critical evidence is not sufficient; an empty list means sufficient.
    """
    policy = policy or load_policy()
    snapshot = latest_snapshot(connection, asset_id)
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
            missing.append(
                f"evidence_snapshot:policy_version:{snapshot['policy_version']}")
        if _aware(snapshot["expires_at"]) <= now:
            missing.append("evidence_snapshot:expired")
        missing.extend(snapshot_provenance_problems(snapshot, policy))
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
            "producer": snapshot["producer"],
            "source_time": _iso(snapshot["source_time"]),
            "collected_at": _iso(snapshot["collected_at"]),
            "expires_at": _iso(snapshot["expires_at"]),
            "outcome": snapshot["outcome"],
            "content_sha256": snapshot["content_sha256"],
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


def _unresolved(session, asset_id) -> list[AssetRiskEvent]:
    """Unresolved warnings: any non-INFO event, and any hard-flag event."""
    hard = list(hard_flag_categories())
    return list(session.execute(
        select(AssetRiskEvent)
        .where(AssetRiskEvent.asset_registry_id == asset_id)
        .where((AssetRiskEvent.severity != "INFO")
               | AssetRiskEvent.risk_category.in_(hard))
        .where(AssetRiskEvent.review_status.in_(UNRESOLVED_REVIEW_STATES))
        .order_by(AssetRiskEvent.observed_at)
    ).scalars())


def current_certification(connection, asset: dict, now: datetime) -> dict:
    """Validate the signed record behind a RISK_NORMAL state (read time)."""
    coverage = asset.get("risk_coverage")
    coverage = coverage if isinstance(coverage, dict) else {}
    record_id = coverage.get("certification_record_id")
    if coverage.get("status") != CRITICAL_COVERAGE_VERIFIED or record_id is None:
        return {"valid": False, "problems": ["certification:missing_or_legacy"],
                "record": None}
    record = connection.execute(text("""
        SELECT c.id, c.asset_registry_id, c.decision, c.reviewer_id,
               c.policy_version, c.approval_scope, c.valid_until, c.accepted_at,
               c.snapshot_id, r.status AS reviewer_status,
               (SELECT max(id) FROM asset_risk_certifications l
                 WHERE l.asset_registry_id = c.asset_registry_id
                   AND l.decision IN ('CERTIFY_RISK_NORMAL','RESOLVE_TO_UNKNOWN'))
                   AS latest_state_record
        FROM asset_risk_certifications c
        JOIN risk_reviewers r ON r.reviewer_id = c.reviewer_id
        WHERE c.id = :id
    """), {"id": int(record_id)}).mappings().first()
    if record is None:
        return {"valid": False, "problems": ["certification:record_missing"],
                "record": None}
    problems: list[str] = []
    if str(record["asset_registry_id"]) != str(asset["id"]) or (
        record["decision"] != "CERTIFY_RISK_NORMAL"
    ):
        problems.append("certification:record_mismatch")
    if record["latest_state_record"] != record["id"]:
        problems.append("certification:superseded")
    if record["reviewer_status"] != "ACTIVE":
        problems.append("certification:reviewer_revoked")
    valid_until = _aware(record["valid_until"])
    if valid_until is None or valid_until <= now:
        problems.append("certification:expired")
    if record["policy_version"] != RISK_POLICY_VERSION:
        problems.append("certification:policy_version_changed")
    return {"valid": not problems, "problems": problems, "record": {
        "id": record["id"], "reviewer_id": record["reviewer_id"],
        "approval_scope": record["approval_scope"],
        "policy_version": record["policy_version"],
        "valid_until": _iso(record["valid_until"]),
        "accepted_at": _iso(record["accepted_at"]),
        "snapshot_id": record["snapshot_id"]}}


# ---------------------------------------------------------------------------
# Signed submission
# ---------------------------------------------------------------------------


def _audit_rejection(factory, request: ReviewRequest, exc: ReviewRejected) -> None:
    try:
        with factory.begin() as session:
            audit_asset_event(
                session, action="asset_risk_review_rejected",
                asset_id=getattr(request, "asset_id", "unknown"), before=None,
                after={"reviewer_id": getattr(request, "reviewer_id", None),
                       "decision": getattr(request, "decision", None),
                       "nonce": getattr(request, "nonce", None),
                       "code": exc.code, "detail": exc.detail[:500]},
                actor_id=f"reviewer-claim:{getattr(request, 'reviewer_id', '')}"[:200],
                actor_type="user")
    except Exception:
        LOG.exception("Could not audit a rejected asset risk review")


def submit_signed_review(factory, request: ReviewRequest) -> dict:
    """Authenticate, then apply one signed reviewer decision.

    Phase 1 (own transaction, committed): reviewer + window + signature, then
    the nonce is consumed, so an authentic request can never be replayed,
    even if phase 2 refuses it. Phase 2 (own transaction): every risk
    precondition under the asset row lock and the reviewer row share lock.
    Every refusal is audited.
    """
    try:
        with factory.begin() as session:
            auth = verify_and_consume(session, request)
    except ReviewRejected as exc:
        _audit_rejection(factory, request, exc)
        raise
    try:
        with factory.begin() as session:
            return _apply(session, request, auth)
    except ReviewRejected as exc:
        _audit_rejection(factory, request, exc)
        raise


def _apply(session, request: ReviewRequest, auth: dict) -> dict:
    from app.services.asset_risk_service import lock_asset_row

    policy = load_policy()  # server policy only, never from the request
    # Lock order (same as revocation): reviewer key, then asset row.
    reviewer = get_reviewer(session, request.reviewer_id, lock="share")
    if reviewer is None or reviewer["status"] != "ACTIVE":
        raise ReviewRejected("reviewer_revoked")
    asset = session.get(AssetRegistry, request.asset_id)
    if asset is None:
        raise ReviewRejected("unknown_asset", status=404)
    lock_asset_row(session, asset)
    now = db_now(session)
    if request.policy_version != RISK_POLICY_VERSION:
        raise ReviewRejected("policy_version_mismatch",
                             f"server policy is {RISK_POLICY_VERSION}", status=409)
    if not policy_approved_for(request.approval_scope, RISK_POLICY_VERSION):
        raise ReviewRejected("policy_not_approved_for_scope",
                             f"{RISK_POLICY_VERSION} is not approved for "
                             f"{request.approval_scope}", status=409)
    # Snapshots are immutable (append-only); no row lock needed or allowed.
    snapshot = latest_snapshot(session, asset.id)
    if snapshot is None or snapshot["id"] != request.snapshot_id:
        raise ReviewRejected("snapshot_not_latest", status=409)
    if snapshot["content_sha256"] != request.snapshot_sha256:
        raise ReviewRejected("snapshot_hash_mismatch", status=409)
    integrity = [p for p in snapshot_provenance_problems(snapshot, policy)
                 if p.startswith("evidence_snapshot:")]
    if integrity:
        raise ReviewRejected("evidence_not_trusted", ", ".join(integrity), status=409)

    authorization_before = asset.authorization_state
    if request.decision == "CERTIFY_RISK_NORMAL":
        outcome = _certify(session, asset, request, auth, snapshot, now, policy)
    elif request.decision == "ACKNOWLEDGE_ELEVATED_RISK":
        outcome = _acknowledge(session, asset, request, auth, snapshot, now)
    else:
        outcome = _resolve(session, asset, request, auth, snapshot, now, policy)
    session.flush()
    if asset.authorization_state != authorization_before:
        raise RuntimeError("Authorization changed during risk review")
    return outcome


def _record(session, asset, request, auth, snapshot, now, previous, new,
            valid_until=None) -> dict:
    return append_decision_record(session, {
        "asset_registry_id": asset.id,
        "reviewer_id": request.reviewer_id,
        "key_fingerprint": auth["reviewer"]["key_fingerprint"],
        "decision": request.decision,
        "snapshot_id": snapshot["id"],
        "snapshot_sha256": snapshot["content_sha256"],
        "policy_version": request.policy_version,
        "approval_scope": request.approval_scope,
        "issued_at": datetime.fromtimestamp(request.issued_at, tz=UTC),
        "accepted_at": now,
        "valid_until": valid_until,
        "nonce": request.nonce,
        "review_note_sha256": request.review_note_sha256,
        "payload_sha256": auth["payload_sha256"],
        "signature": request.signature,
        "previous_risk_state": previous,
        "new_risk_state": new,
    })


def _event(session, asset, request, record, now, category, previous, new):
    from app.services.asset_risk_service import event_fingerprint

    reference = f"asset_risk_certifications:{record['id']}"
    event = AssetRiskEvent(
        asset_registry_id=asset.id, asset=asset.asset_symbol,
        risk_category=category, severity="INFO",
        source=f"review:{request.reviewer_id}"[:100], source_reference=reference,
        observed_at=now, evidence_summary=request.review_note[:1900],
        previous_risk_state=previous, new_risk_state=new, review_status="RESOLVED",
        event_fingerprint=event_fingerprint(str(asset.id), category,
                                            request.reviewer_id, reference, now),
    )
    with session.begin_nested():
        session.add(event)
        session.flush()
    return event


def _certify(session, asset, request, auth, snapshot, now, policy) -> dict:
    current = asset.risk_state or "RISK_UNKNOWN"
    if current not in CERTIFIABLE_FROM:
        raise RiskCertificationRefused(f"Cannot certify RISK_NORMAL from {current}")
    evidence = critical_evidence_status(session, asset.id, now, policy)
    if not evidence["sufficient"]:
        raise RiskCertificationRefused(
            "Critical risk evidence missing or not current: "
            + ", ".join(evidence["missing"]))
    if _unresolved(session, asset.id):
        raise RiskCertificationRefused("Unresolved risk warnings exist for this asset")

    valid_until = now + timedelta(seconds=policy.certification_ttl_seconds)
    record = _record(session, asset, request, auth, snapshot, now, current,
                     "RISK_NORMAL", valid_until)
    event = _event(session, asset, request, record, now, CERTIFICATION_CATEGORY,
                   current, "RISK_NORMAL")
    asset.risk_state = "RISK_NORMAL"
    asset.risk_policy_version = RISK_POLICY_VERSION
    asset.risk_coverage = {
        "status": CRITICAL_COVERAGE_VERIFIED,
        "certification_record_id": record["id"],
        "certification_record_hash": record["record_hash"],
        "approval_scope": request.approval_scope,
        "coverage_level": evidence["coverage_level"],
        "risk_coverage_incomplete": evidence["risk_coverage_incomplete"],
        "flags": evidence["flags"],
        "critical_categories": {c: evidence["coverage"][c]
                                for c in CRITICAL_COVERAGE_CATEGORIES},
        "non_critical_categories": {c: evidence["coverage"][c]
                                    for c in NON_CRITICAL_CATEGORIES},
        "evidence_snapshot": evidence["snapshot"],
        "policy_version": RISK_POLICY_VERSION,
        "reviewed_by": request.reviewer_id,
        "reviewer_key_fingerprint": auth["reviewer"]["key_fingerprint"],
        "certified_at": now.isoformat(),
        "certification_expires_at": valid_until.isoformat(),
        "fully_screened": False,
        "missing_evidence": [],
    }
    asset.last_risk_evaluated_at = now
    asset.risk_recheck_at = valid_until
    session.flush()
    audit_asset_event(
        session, action="asset_risk_certified_normal", asset_id=asset.id,
        before={"risk_state": current},
        after={"risk_state": "RISK_NORMAL",
               "certification_record_id": record["id"],
               "record_hash": record["record_hash"],
               "evidence_snapshot_id": snapshot["id"],
               "snapshot_sha256": snapshot["content_sha256"],
               "policy_version": RISK_POLICY_VERSION,
               "approval_scope": request.approval_scope,
               "reviewer_id": request.reviewer_id,
               "key_fingerprint": auth["reviewer"]["key_fingerprint"],
               "nonce": request.nonce,
               "valid_until": valid_until.isoformat(),
               "authorization_state": asset.authorization_state,
               "authorization_unchanged": True},
        actor_id=f"reviewer:{request.reviewer_id}", actor_type="user")
    return {"decision": request.decision, "risk_state": "RISK_NORMAL",
            "certification_record_id": record["id"], "event_id": str(event.id),
            "valid_until": valid_until.isoformat(),
            "approval_scope": request.approval_scope}


def _acknowledge(session, asset, request, auth, snapshot, now) -> dict:
    current = asset.risk_state or "RISK_UNKNOWN"
    events = _unresolved(session, asset.id)
    if current not in ELEVATED and not events:
        raise RiskReviewRefused(f"Nothing to review: {current} with no open events")
    acknowledged = [e for e in events if e.review_status == "OPEN"]
    for e in acknowledged:
        e.review_status = "ACKNOWLEDGED"
    record = _record(session, asset, request, auth, snapshot, now, current, current)
    session.flush()
    audit_asset_event(
        session, action="asset_risk_review_acknowledged", asset_id=asset.id,
        before={"risk_state": current},
        after={"risk_state": current, "reviewer_id": request.reviewer_id,
               "certification_record_id": record["id"],
               "acknowledged_events": [str(e.id) for e in acknowledged]},
        actor_id=f"reviewer:{request.reviewer_id}", actor_type="user")
    return {"decision": request.decision, "risk_state": current,
            "acknowledged": len(acknowledged),
            "certification_record_id": record["id"]}


def _resolve(session, asset, request, auth, snapshot, now, policy) -> dict:
    from app.services.asset_risk_market_evidence import recompute_checks_from_raw

    current = asset.risk_state or "RISK_UNKNOWN"
    events = _unresolved(session, asset.id)
    if current not in ELEVATED and not events:
        raise RiskReviewRefused(f"Nothing to review: {current} with no open events")
    if _aware(snapshot["expires_at"]) <= now:
        raise RiskReviewRefused("Current market evidence is required: snapshot expired")
    recomputed = recompute_checks_from_raw(
        snapshot["raw_inputs"], _aware(snapshot["collected_at"]), policy) or {}
    still_failing = sorted({
        c.category for c in CRITICAL_CHECKS
        if (recomputed.get(c.name) or {}).get("outcome") != PASS
        and any(e.risk_category == c.category for e in events)
    })
    if still_failing:
        raise RiskReviewRefused("Current evidence still fails for: "
                                + ", ".join(still_failing))
    unverifiable = sorted({e.risk_category for e in events
                           if e.risk_category not in CRITICAL_COVERAGE_CATEGORIES})
    for e in events:
        e.review_status = "RESOLVED"
    record = _record(session, asset, request, auth, snapshot, now, current,
                     "RISK_UNKNOWN")
    _event(session, asset, request, record, now, REVIEW_CATEGORY, current,
           "RISK_UNKNOWN")
    before_categories = list(asset.risk_categories or [])
    asset.risk_state = "RISK_UNKNOWN"
    asset.risk_categories = []
    asset.risk_coverage = {"status": RISK_COVERAGE_INCOMPLETE, "inputs": {},
                           "missing_evidence": ["signed_certification"],
                           "reviewed_at": now.isoformat(),
                           "reviewed_by": request.reviewer_id,
                           "review_record_id": record["id"]}
    session.flush()
    audit_asset_event(
        session, action="asset_risk_review_resolved", asset_id=asset.id,
        before={"risk_state": current, "risk_categories": before_categories},
        after={"risk_state": "RISK_UNKNOWN", "reviewer_id": request.reviewer_id,
               "certification_record_id": record["id"],
               "resolved_events": [str(e.id) for e in events],
               "resolved_without_market_evidence": unverifiable,
               "evidence_snapshot_id": snapshot["id"],
               "authorization_state": asset.authorization_state,
               "authorization_unchanged": True},
        actor_id=f"reviewer:{request.reviewer_id}", actor_type="user")
    return {"decision": request.decision, "risk_state": "RISK_UNKNOWN",
            "resolved": len(events),
            "resolved_without_market_evidence": unverifiable,
            "certification_record_id": record["id"]}
