"""Durable audit journal writes for Day-1 lifecycle actions.

Every write goes to ``audit_events`` inside the caller's transaction, so an
audit record exists exactly when the audited change commits. Callers pass
only non-secret identifiers (owner IDs, wallet addresses, statuses, counts);
this module never receives credentials, signatures or API keys.

OBSERVATION ONLY. NO TRADING.
"""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import text

# Follow / Watchlist (Prompt 2B section 19)
TRADER_FOLLOWED = "TRADER_FOLLOWED"
TRADER_UNFOLLOWED = "TRADER_UNFOLLOWED"
WATCHLIST_SLOT_REQUESTED = "WATCHLIST_SLOT_REQUESTED"
WATCHLIST_SLOT_RELEASED = "WATCHLIST_SLOT_RELEASED"
WATCHLIST_FULL_ATTEMPT = "WATCHLIST_FULL_ATTEMPT"
# Monitoring became ACTIVE for a consenting wallet (campaign defect D3).
WATCHLIST_MONITORING_ACTIVATED = "WATCHLIST_MONITORING_ACTIVATED"
# Consent revocation that starts a release (slot still held until RELEASED).
MONITORING_CONSENT_REVOKED = "MONITORING_CONSENT_REVOKED"

# Source events (Prompt 2C section 12 / 2E section 16)
DUPLICATE_IGNORED = "DUPLICATE_IGNORED"

ACTOR_TYPES = frozenset({"service", "system", "user"})


def record_audit(
    executor,
    *,
    action: str,
    target: str | None,
    after: dict[str, Any],
    before: dict[str, Any] | None = None,
    actor_type: str = "service",
    actor_id: str | None = None,
) -> None:
    """Insert one audit record using the caller's Session or Connection."""

    if actor_type not in ACTOR_TYPES:
        raise ValueError("Invalid audit actor type")
    if actor_type == "user" and not actor_id:
        raise ValueError("User audit records require an actor ID")

    executor.execute(
        text("""
            INSERT INTO audit_events
                (actor_type, actor_id, action, target, before_state,
                 after_state)
            VALUES
                (:actor_type, :actor_id, :action, :target,
                 CAST(:before AS jsonb), CAST(:after AS jsonb))
        """),
        {
            "actor_type": actor_type,
            "actor_id": actor_id,
            "action": action,
            "target": target,
            "before": (
                json.dumps(before, default=str) if before is not None else None
            ),
            "after": json.dumps(after, default=str),
        },
    )
