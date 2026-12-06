"""
FomoCopy 2D - Asset Risk Service.

Conservative risk assessment and warning records.

NO TRADING.
NO SIGNING.
NO ORDER EXECUTION.
NO FUNDS MOVEMENT.
"""

from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
from json import dumps
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.asset_registry import AssetRegistry
from app.models.asset_risk_event import AssetRiskEvent


BLOCKING = frozenset({
    "MARKET_SUSPENSION",
    "UNVERIFIED_ASSET",
    "SECURITY_RISK",
    "EXTERNAL_SCAM_WARNING",
})

LEVELS = {
    "INFO": "RISK_NORMAL",
    "WARNING": "RISK_CAUTION",
    "HIGH": "RISK_HIGH",
    "CRITICAL": "RISK_BLOCKED",
}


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
        observed_at.astimezone(
            timezone.utc
        ).isoformat(),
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
        raise ValueError(
            "Persisted asset required"
        )

    fingerprint = event_fingerprint(
        str(asset.id),
        category,
        source,
        source_reference or "",
        observed_at,
    )

    query = select(AssetRiskEvent).where(
        AssetRiskEvent.event_fingerprint
        == fingerprint
    )

    existing = session.execute(
        query
    ).scalar_one_or_none()

    if existing is not None:
        return existing

    current = asset.risk_state or "RISK_UNKNOWN"

    target = LEVELS[severity]

    if category in BLOCKING:
        target = "RISK_BLOCKED"

    priority = {
        "RISK_UNKNOWN": 0,
        "RISK_NORMAL": 1,
        "RISK_CAUTION": 2,
        "RISK_HIGH": 3,
        "RISK_BLOCKED": 4,
    }

    new_state = (
        target
        if priority[target] > priority.get(current, 0)
        else current
    )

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

    return event
