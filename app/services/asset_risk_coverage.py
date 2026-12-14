"""
FomoCopy V1 - Per-category Asset Risk coverage and audit evidence.

Each (asset, risk category) pair has one durable coverage row:

- VERIFIED:        fresh evidence from a named source, with an expiry.
- NOT_CONFIGURED:  no evidence source is configured for this category.
- NOT_AVAILABLE:   a source exists but could not supply evidence.
- FAILED:          the check ran and failed.

Freshness is recomputed at read time from verified_at / expires_at, so a
VERIFIED row silently ages out. Every coverage change, asset registration,
risk warning and RISK_NORMAL certification is written to audit_events with
before/after state in the caller's transaction.

Coverage never changes risk_state or authorization_state by itself.

NO TRADING. NO SIGNING. NO ORDERS.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import text

from app.models.asset_registry import RISK_CATEGORIES

CATEGORY_STATUSES = frozenset({"VERIFIED", "NOT_CONFIGURED", "NOT_AVAILABLE", "FAILED"})
DEFAULT_ACTOR = "asset-risk-service"


def audit_asset_event(
    session,
    *,
    action: str,
    asset_id: Any,
    before: dict | None,
    after: dict,
    actor_id: str = DEFAULT_ACTOR,
    actor_type: str = "service",
) -> None:
    """Append one asset-risk audit record in the caller's transaction."""
    session.execute(
        text("""
            INSERT INTO audit_events
                (actor_type, actor_id, action, target, before_state, after_state)
            VALUES (:actor_type, :actor, :action, :target,
                    CAST(:before AS jsonb), CAST(:after AS jsonb))
        """),
        {
            "actor_type": actor_type,
            "actor": actor_id,
            "action": action,
            "target": f"asset:{asset_id}",
            "before": json.dumps(before, default=str) if before is not None else None,
            "after": json.dumps(after, default=str),
        },
    )


def _aware(value: datetime, field: str) -> datetime:
    if (
        not isinstance(value, datetime)
        or value.tzinfo is None
        or value.utcoffset() is None
    ):
        raise ValueError(f"Timezone-aware timestamp required for {field}")
    return value.astimezone(UTC)


def _current_row(session, asset_id, category: str) -> dict | None:
    row = session.execute(
        text("""
            SELECT status, source, source_reference, verified_at, expires_at
            FROM asset_risk_category_coverage
            WHERE asset_registry_id = :asset AND risk_category = :category
            FOR UPDATE
        """),
        {"asset": asset_id, "category": category},
    ).mappings().first()
    return dict(row) if row is not None else None


def record_category_coverage(
    session,
    *,
    asset,
    category: str,
    status: str,
    source: str | None,
    verified_at: datetime | None = None,
    max_age: timedelta | None = None,
    source_reference: str | None = None,
    detail: dict | None = None,
    actor_id: str = DEFAULT_ACTOR,
    now: datetime | None = None,
) -> dict:
    """Record coverage evidence for one asset and risk category (audited)."""
    if category not in RISK_CATEGORIES:
        raise ValueError(f"Unknown risk category: {category}")
    if status not in CATEGORY_STATUSES:
        raise ValueError(f"Invalid coverage status: {status}")
    if getattr(asset, "id", None) is None:
        raise ValueError("Persisted asset required")
    expires_at = None
    if status == "VERIFIED":
        if not isinstance(source, str) or not source.strip():
            raise ValueError("Verified coverage requires a source")
        if not isinstance(max_age, timedelta) or max_age <= timedelta(0):
            raise ValueError("Verified coverage requires a positive max_age")
        verified_at = _aware(verified_at, "verified_at")
        current = _aware(now or datetime.now(UTC), "now")
        if verified_at > current + timedelta(seconds=60):
            raise ValueError("Coverage evidence is from the future")
        expires_at = verified_at + max_age
        if expires_at < current:
            raise ValueError("Coverage evidence is already expired")
    else:
        verified_at = None
    before = _current_row(session, asset.id, category)
    after = {
        "risk_category": category,
        "status": status,
        "source": source.strip() if isinstance(source, str) else None,
        "source_reference": source_reference,
        "verified_at": verified_at.isoformat() if verified_at else None,
        "expires_at": expires_at.isoformat() if expires_at else None,
    }
    session.execute(
        text("""
            INSERT INTO asset_risk_category_coverage
                (asset_registry_id, risk_category, status, source,
                 source_reference, verified_at, expires_at, recorded_by,
                 detail, updated_at)
            VALUES (:asset, :category, :status, :source, :reference,
                    :verified_at, :expires_at, :actor,
                    CAST(:detail AS jsonb), now())
            ON CONFLICT (asset_registry_id, risk_category) DO UPDATE SET
                status = EXCLUDED.status,
                source = EXCLUDED.source,
                source_reference = EXCLUDED.source_reference,
                verified_at = EXCLUDED.verified_at,
                expires_at = EXCLUDED.expires_at,
                recorded_by = EXCLUDED.recorded_by,
                detail = EXCLUDED.detail,
                updated_at = now()
        """),
        {
            "asset": asset.id,
            "category": category,
            "status": status,
            "source": after["source"],
            "reference": source_reference,
            "verified_at": verified_at,
            "expires_at": expires_at,
            "actor": actor_id,
            "detail": json.dumps(detail or {}, default=str),
        },
    )
    audit_asset_event(
        session,
        action="asset_risk_category_coverage_recorded",
        asset_id=asset.id,
        before=before,
        after={**after, "asset_symbol": getattr(asset, "asset_symbol", None),
               "risk_state": getattr(asset, "risk_state", None),
               "authorization_state": getattr(asset, "authorization_state", None)},
        actor_id=actor_id,
    )
    return after


def ensure_category_rows(session, asset, *, actor_id: str = DEFAULT_ACTOR) -> int:
    """Make every missing category explicit as NOT_CONFIGURED (audited).

    Existing rows (including VERIFIED ones) are never touched, so absence
    of evidence is always recorded, never mistaken for coverage.
    """
    inserted = session.execute(
        text("""
            INSERT INTO asset_risk_category_coverage
                (asset_registry_id, risk_category, status, recorded_by)
            SELECT :asset, category, 'NOT_CONFIGURED', :actor
            FROM unnest(CAST(:categories AS text[])) AS category
            ON CONFLICT (asset_registry_id, risk_category) DO NOTHING
            RETURNING risk_category
        """),
        {"asset": asset.id, "actor": actor_id, "categories": list(RISK_CATEGORIES)},
    ).scalars().all()
    if inserted:
        audit_asset_event(
            session,
            action="asset_risk_category_coverage_initialized",
            asset_id=asset.id,
            before=None,
            after={"asset_symbol": asset.asset_symbol,
                   "status": "NOT_CONFIGURED",
                   "categories": sorted(inserted)},
            actor_id=actor_id,
        )
    return len(inserted)


def persist_certified_coverage(
    session,
    *,
    asset,
    inputs: dict[str, dict[str, Any]],
    max_age: timedelta,
    certified_at: datetime,
    actor_id: str = DEFAULT_ACTOR,
) -> None:
    """Store the VERIFIED per-category inputs used by a certification."""
    for category, item in inputs.items():
        verified_at = datetime.fromisoformat(item["verified_at"])
        record_category_coverage(
            session,
            asset=asset,
            category=category,
            status="VERIFIED",
            source=item["source"],
            verified_at=verified_at,
            max_age=max_age,
            source_reference=item.get("reference"),
            detail={"via": "certify_risk_normal"},
            actor_id=actor_id,
            now=certified_at,
        )
