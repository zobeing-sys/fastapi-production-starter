"""
FomoCopy 2D - Asset Risk Service.

Conservative risk assessment and warning records.

NO TRADING.
NO SIGNING.
NO ORDER EXECUTION.
NO FUNDS MOVEMENT.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from hashlib import sha256
from json import dumps
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.asset_registry import RISK_CATEGORIES, AssetRegistry
from app.models.asset_risk_event import AssetRiskEvent
from app.services.asset_risk_coverage import (
    audit_asset_event,
    persist_certified_coverage,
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
# certify_risk_normal(), which requires verified, complete critical coverage.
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

# Every risk category must carry fresh VERIFIED evidence before an asset can
# be certified RISK_NORMAL. This is deliberately the full category list: no
# subset has been approved as "sufficient", so the conservative default is
# all of them.
CRITICAL_COVERAGE_CATEGORIES: tuple[str, ...] = tuple(RISK_CATEGORIES)

CERTIFICATION_CATEGORY = "RISK_COVERAGE_VERIFIED"

UNRESOLVED_REVIEW_STATES = ("OPEN", "ACKNOWLEDGED", "REQUIRES_REVIEW")

CERTIFIABLE_FROM = frozenset({"RISK_UNKNOWN", "RISK_NORMAL"})


class RiskCertificationRefused(ValueError):
    """RISK_NORMAL certification preconditions were not met."""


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


def _aware(value: Any, field: str) -> datetime:
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(
                value.replace("Z", "+00:00")
            )
        except ValueError as exc:
            raise RiskCertificationRefused(
                f"Invalid timestamp for {field}"
            ) from exc

    if (
        not isinstance(value, datetime)
        or value.tzinfo is None
        or value.utcoffset() is None
    ):
        raise RiskCertificationRefused(
            f"Timezone-aware timestamp required for {field}"
        )

    return value.astimezone(UTC)


def validate_critical_coverage(
    coverage_inputs: Any,
    *,
    certified_at: datetime,
    max_evidence_age: timedelta,
) -> dict[str, dict[str, Any]]:
    """
    Verify that every critical risk category has fresh VERIFIED evidence.

    Returns the normalized coverage inputs. Raises
    RiskCertificationRefused on any gap.
    """

    if not isinstance(coverage_inputs, dict):
        raise RiskCertificationRefused(
            "Coverage inputs must be a mapping"
        )

    missing = [
        category
        for category in CRITICAL_COVERAGE_CATEGORIES
        if category not in coverage_inputs
    ]

    if missing:
        raise RiskCertificationRefused(
            "Critical risk coverage incomplete: "
            + ", ".join(missing)
        )

    normalized: dict[str, dict[str, Any]] = {}

    for category in CRITICAL_COVERAGE_CATEGORIES:
        item = coverage_inputs[category]

        if not isinstance(item, dict):
            raise RiskCertificationRefused(
                f"Invalid coverage evidence for {category}"
            )

        if item.get("status") != "VERIFIED":
            raise RiskCertificationRefused(
                f"Coverage for {category} is not VERIFIED"
            )

        source = item.get("source")

        if not isinstance(source, str) or not source.strip():
            raise RiskCertificationRefused(
                f"Coverage source required for {category}"
            )

        verified_at = _aware(
            item.get("verified_at"),
            f"{category}.verified_at",
        )

        age = certified_at - verified_at

        if age < timedelta(0):
            raise RiskCertificationRefused(
                f"Coverage for {category} is from the future"
            )

        if age > max_evidence_age:
            raise RiskCertificationRefused(
                f"Coverage for {category} is stale"
            )

        reference = item.get("reference")

        normalized[category] = {
            "status": "VERIFIED",
            "source": source.strip(),
            "verified_at": verified_at.isoformat(),
            "reference": (
                reference if isinstance(reference, str) else None
            ),
        }

    return normalized


def certify_risk_normal(
    session: Session,
    *,
    asset: AssetRegistry,
    coverage_inputs: dict[str, dict[str, Any]],
    source: str,
    evidence_summary: str,
    certified_at: datetime,
    max_evidence_age: timedelta,
    source_reference: str | None = None,
) -> AssetRiskEvent:
    """
    The only path to RISK_NORMAL.

    Requires ALL of:
    - the asset is RISK_UNKNOWN or already RISK_NORMAL (elevated risk is
      never downgraded here; that needs a separate reviewed process);
    - fresh VERIFIED evidence for every critical risk category;
    - no unresolved non-INFO risk event for the asset.

    Records an auditable AssetRiskEvent with previous and new state.
    Authorization is never read or written.

    The caller controls the transaction. This function never commits.
    """

    if not source or not evidence_summary:
        raise ValueError("Source and evidence summary required")

    if not isinstance(max_evidence_age, timedelta) or (
        max_evidence_age <= timedelta(0)
    ):
        raise ValueError("Positive max_evidence_age required")

    certified_at = _aware(certified_at, "certified_at")

    if asset.id is None:
        raise ValueError("Persisted asset required")

    lock_asset_row(session, asset)

    authorization_before = asset.authorization_state
    current = asset.risk_state or "RISK_UNKNOWN"

    if current not in CERTIFIABLE_FROM:
        raise RiskCertificationRefused(
            f"Cannot certify RISK_NORMAL from {current}"
        )

    inputs = validate_critical_coverage(
        coverage_inputs,
        certified_at=certified_at,
        max_evidence_age=max_evidence_age,
    )

    unresolved = session.execute(
        select(AssetRiskEvent.id)
        .where(AssetRiskEvent.asset_registry_id == asset.id)
        .where(AssetRiskEvent.severity != "INFO")
        .where(
            AssetRiskEvent.review_status.in_(
                UNRESOLVED_REVIEW_STATES
            )
        )
        .limit(1)
    ).first()

    if unresolved is not None:
        raise RiskCertificationRefused(
            "Unresolved risk warnings exist for this asset"
        )

    fingerprint = event_fingerprint(
        str(asset.id),
        CERTIFICATION_CATEGORY,
        source,
        source_reference or "",
        certified_at,
    )

    event = AssetRiskEvent(
        asset_registry_id=asset.id,
        asset=asset.asset_symbol,
        risk_category=CERTIFICATION_CATEGORY,
        severity="INFO",
        source=source,
        source_reference=source_reference,
        observed_at=certified_at,
        evidence_summary=evidence_summary,
        previous_risk_state=current,
        new_risk_state="RISK_NORMAL",
        review_status="OPEN",
        event_fingerprint=fingerprint,
    )

    with session.begin_nested():
        session.add(event)
        session.flush()

    oldest = min(
        datetime.fromisoformat(item["verified_at"])
        for item in inputs.values()
    )

    asset.risk_state = "RISK_NORMAL"
    asset.risk_coverage = {
        "status": "RISK_COVERAGE_COMPLETE",
        "inputs": inputs,
        "missing_evidence": [],
        "certified_at": certified_at.isoformat(),
        "certification_event_fingerprint": fingerprint,
    }
    asset.last_risk_evaluated_at = certified_at
    asset.risk_recheck_at = oldest + max_evidence_age

    if asset.authorization_state != authorization_before:
        raise RuntimeError("Authorization changed during risk certification")

    # Per-category coverage rows: the certification's inputs become durable,
    # individually expiring evidence.
    persist_certified_coverage(
        session,
        asset=asset,
        inputs=inputs,
        max_age=max_evidence_age,
        certified_at=certified_at,
    )
    audit_asset_event(
        session,
        action="asset_risk_certified_normal",
        asset_id=asset.id,
        before={"risk_state": current},
        after={
            "risk_state": "RISK_NORMAL",
            "risk_coverage_status": "RISK_COVERAGE_COMPLETE",
            "categories": sorted(inputs),
            "certified_at": certified_at.isoformat(),
            "risk_recheck_at": asset.risk_recheck_at.isoformat(),
            "event_fingerprint": fingerprint,
            "source": source,
            "authorization_state": asset.authorization_state,
            "authorization_unchanged": True,
        },
    )

    return event
