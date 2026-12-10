"""
FomoCopy 2D - Asset Risk Service.

Conservative risk assessment and warning records.

NO TRADING.
NO SIGNING.
NO ORDER EXECUTION.
NO FUNDS MOVEMENT.
"""

from __future__ import annotations

from datetime import UTC, datetime
from hashlib import sha256
from json import dumps
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.asset_registry import AssetRegistry
from app.models.asset_risk_event import AssetRiskEvent
from app.services.asset_risk_certification import (  # noqa: F401  (re-export)
    CERTIFIABLE_FROM,
    CERTIFICATION_CATEGORY,
    REVIEW_DECISIONS,
    UNRESOLVED_REVIEW_STATES,
    RiskCertificationRefused,
    RiskReviewRefused,
    certify_risk_normal,
    review_elevated_risk,
)
from app.services.asset_risk_coverage import audit_asset_event
from app.services.asset_risk_policy import (  # noqa: F401  (re-export)
    CRITICAL_COVERAGE_CATEGORIES,
)

BLOCKING = frozenset({
    "MARKET_SUSPENSION",
    "UNVERIFIED_ASSET",
    "SECURITY_RISK",
    "EXTERNAL_SCAM_WARNING",
})

# Severity -> minimum risk state implied by a warning.
#
# INFO implies NO risk state. An informational observation is not evidence
# that an asset is safe, so it must never promote RISK_UNKNOWN (or anything
# else) to RISK_NORMAL. RISK_NORMAL is reachable only through
# certify_risk_normal(), a reviewed certification that requires fresh,
# passing evidence for every critical check (asset_risk_policy).
LEVELS: dict[str, str | None] = {
    "INFO": None,
    "WARNING": "RISK_CAUTION",
    "HIGH": "RISK_HIGH",
    "CRITICAL": "RISK_BLOCKED",
}

RISK_PRIORITY = {
    "RISK_UNKNOWN": 0,
    "RISK_NORMAL": 1,
    "RISK_CAUTION": 2,
    "RISK_HIGH": 3,
    "RISK_BLOCKED": 4,
}

# Master §22: a credible manipulation warning is a hard flag even when its
# source reports it below HIGH severity.
HARD_FLAG_MIN_HIGH = frozenset({"MARKET_MANIPULATION_RISK"})


def evaluate_risk(
    evidence: list[dict[str, Any]],
) -> dict[str, Any]:
    """
    Evaluate supplied risk evidence.

    Missing or incomplete evidence never
    produces RISK_NORMAL.
    """

    if not isinstance(evidence, list):
        raise ValueError("Evidence must be a list")

    if not evidence:
        return {
            "risk_state": "RISK_UNKNOWN",
            "coverage": {
                "status": "RISK_COVERAGE_INCOMPLETE",
                "inputs": {},
                "missing_evidence": ["risk_evidence"],
            },
            "categories": [],
        }

    categories: set[str] = set()
    severities: list[str] = []

    for item in evidence:
        if not isinstance(item, dict):
            raise ValueError("Invalid evidence")

        category = item.get("category")
        severity = item.get("severity")

        if (
            not isinstance(category, str)
            or not category.strip()
            or severity not in LEVELS
        ):
            raise ValueError(
                "Invalid risk category or severity"
            )

        categories.add(category)
        severities.append(severity)

    if categories & BLOCKING:
        risk = "RISK_BLOCKED"
    elif "CRITICAL" in severities:
        risk = "RISK_BLOCKED"
    elif "HIGH" in severities:
        risk = "RISK_HIGH"
    elif "WARNING" in severities:
        risk = "RISK_CAUTION"
    else:
        risk = "RISK_UNKNOWN"

    return {
        "risk_state": risk,
        "coverage": {
            "status": "RISK_COVERAGE_INCOMPLETE",
            "inputs": {},
            "missing_evidence": [
                "independent_market_checks"
            ],
        },
        "categories": sorted(categories),
    }


def event_fingerprint(
    asset_id: str,
    category: str,
    source: str,
    reference: str,
    observed_at: datetime,
) -> str:
    """
    Produce a deterministic warning fingerprint.
    """

    if (
        observed_at.tzinfo is None
        or observed_at.utcoffset() is None
    ):
        raise ValueError(
            "Timezone-aware timestamp required"
        )

    data = [
        str(asset_id),
        category,
        source,
        reference,
        observed_at.astimezone(UTC).isoformat(),
    ]

    encoded = dumps(
        data,
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("utf-8")

    return sha256(encoded).hexdigest()


def record_risk_warning(
    session: Session,
    *,
    asset: AssetRegistry,
    category: str,
    severity: str,
    source: str,
    evidence_summary: str,
    observed_at: datetime,
    source_reference: str | None = None,
) -> AssetRiskEvent:
    """
    Persist a risk warning.

    The caller controls the transaction.
    This function never commits.
    """

    if (
        severity not in LEVELS
        or not category
        or not source
        or not evidence_summary
    ):
        raise ValueError("Invalid warning")

    if (
        observed_at.tzinfo is None
        or observed_at.utcoffset() is None
    ):
        raise ValueError(
            "Timezone-aware timestamp required"
        )

    if asset.id is None:
        raise ValueError("Persisted asset required")

    # Serialize every risk-state write on this asset so a concurrent
    # certification cannot overwrite an escalation (or vice versa).
    lock_asset_row(session, asset)

    fingerprint = event_fingerprint(
        str(asset.id),
        category,
        source,
        source_reference or "",
        observed_at,
    )

    query = select(AssetRiskEvent).where(
        AssetRiskEvent.event_fingerprint == fingerprint
    )

    existing = session.execute(
        query
    ).scalar_one_or_none()

    if existing is not None:
        return existing

    current = asset.risk_state or "RISK_UNKNOWN"

    if current not in RISK_PRIORITY:
        # Unrecognized stored state: never guess, escalate conservatively.
        current = "RISK_UNKNOWN"

    new_state = warning_target_state(current, category, severity)

    event = AssetRiskEvent(
        asset_registry_id=asset.id,
        asset=asset.asset_symbol,
        risk_category=category,
        severity=severity,
        source=source,
        source_reference=source_reference,
        observed_at=observed_at,
        evidence_summary=evidence_summary,
        previous_risk_state=current,
        new_risk_state=new_state,
        review_status="OPEN",
        event_fingerprint=fingerprint,
    )

    try:
        with session.begin_nested():
            session.add(event)
            session.flush()

    except IntegrityError:
        existing = session.execute(
            query
        ).scalar_one_or_none()

        if existing is None:
            raise

        return existing

    asset.risk_state = new_state
    asset.last_risk_evaluated_at = observed_at

    categories = (
        asset.risk_categories
        if isinstance(asset.risk_categories, list)
        else []
    )

    asset.risk_categories = sorted(
        set(categories) | {category}
    )

    audit_asset_event(
        session,
        action="asset_risk_warning_recorded",
        asset_id=asset.id,
        before={"risk_state": current, "risk_categories": categories},
        after={
            "risk_state": new_state,
            "risk_categories": asset.risk_categories,
            "risk_category": category,
            "severity": severity,
            "source": source,
            "source_reference": source_reference,
            "observed_at": observed_at.isoformat(),
            "event_fingerprint": fingerprint,
            "authorization_state": getattr(asset, "authorization_state", None),
        },
    )

    return event


def warning_target_state(
    current: str,
    category: str,
    severity: str,
) -> str:
    """
    Resulting risk state after one warning.

    Warnings only ever escalate. INFO (outside a blocking category)
    leaves the state unchanged, so RISK_UNKNOWN stays RISK_UNKNOWN.
    """

    if severity not in LEVELS:
        raise ValueError("Invalid severity")

    target = LEVELS[severity]

    if category in HARD_FLAG_MIN_HIGH and severity != "INFO" and (
        RISK_PRIORITY.get(target or "RISK_UNKNOWN", 0) < RISK_PRIORITY["RISK_HIGH"]
    ):
        target = "RISK_HIGH"

    if category in BLOCKING:
        target = "RISK_BLOCKED"

    if target is None:
        return current

    if RISK_PRIORITY[target] > RISK_PRIORITY.get(current, 0):
        return target

    return current


def lock_asset_row(
    session: Session,
    asset: AssetRegistry,
) -> None:
    """
    Take a row lock on the asset and reload its persisted risk fields.

    Pending in-memory changes are flushed first so they are not lost.
    """

    session.flush()
    session.refresh(asset, with_for_update=True)
