"""Followed traders as the Shadow API shows them, and the new-risk pause.

Owner identity: Base44 signs with the signed-in user's id, and Watchlist,
capital and pause rows use that id. Day-1 Follow rows belong to the single V1
owner ``primary`` (CHECK constraint). ``follow_owner_for`` is the only place
that translates between the two: the configured Base44 id maps to ``primary``
and every other id maps to nobody. It is never inferred from the request.

The pause only stops NEW simulated risk (OPEN / INCREASE). It survives
unfollow and re-follow until the owner resumes. Nothing here grants consent,
starts monitoring or authorizes trading.

SHADOW ONLY. NO TRADING.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import text

from app.core.shadow_api import iso_utc
from app.models.trader_follow import PRIMARY_OWNER_ID
from app.services.audit_journal import record_audit

SHADOW_TRADER_PAUSED = "SHADOW_TRADER_NEW_RISK_PAUSED"
SHADOW_TRADER_RESUMED = "SHADOW_TRADER_NEW_RISK_RESUMED"
HEARTBEAT_MAX_AGE_SECONDS = 30  # same limit as the Watchlist API

_TRADERS_SQL = """
    SELECT c.id AS candidate_id, c.wallet_address, c.display_label, f.followed_at,
           EXISTS (
               SELECT 1 FROM trader_watchlist w
               WHERE w.owner_id = :owner AND w.trader_candidate_id = c.id
                 AND w.status = 'ACTIVE' AND w.monitoring_authorized
                 AND w.consent_granted_at IS NOT NULL
                 AND w.consent_revoked_at IS NULL
                 AND w.last_heartbeat_at BETWEEN
                     clock_timestamp() - make_interval(secs => :max_age)
                     AND clock_timestamp()
           ) AS shadow_active,
           COALESCE((
               SELECT p.new_risk_paused FROM shadow_trader_pause_events p
               WHERE p.owner_id = :owner AND p.trader_candidate_id = c.id
               ORDER BY p.sequence DESC LIMIT 1
           ), false) AS new_risk_paused
    FROM trader_follows f
    JOIN trader_candidates c ON c.id = f.trader_candidate_id
    WHERE f.owner_id = :follow_owner AND f.status = 'FOLLOWED'
      AND (CAST(:wallet AS text) IS NULL OR c.wallet_address = :wallet)
    ORDER BY f.followed_at, c.wallet_address
"""


class OwnerMappingNotConfigured(Exception):
    """SHADOW_PRIMARY_OWNER_ID is not set, so Follow rows have no owner."""


class ShadowTraderNotFound(Exception):
    """The wallet is not followed by this owner."""


def follow_owner_for(owner_id: str, primary_owner_id: str) -> str | None:
    """Follow owner of a signed Base44 owner; None when they own no follows."""
    if not primary_owner_id:
        raise OwnerMappingNotConfigured
    return PRIMARY_OWNER_ID if owner_id == primary_owner_id else None


def _rows(connection, owner_id: str, follow_owner: str | None, wallet: str | None):
    if follow_owner is None:
        return []
    return connection.execute(
        text(_TRADERS_SQL),
        {
            "owner": owner_id,
            "follow_owner": follow_owner,
            "wallet": wallet,
            "max_age": HEARTBEAT_MAX_AGE_SECONDS,
        },
    ).all()


def _serialize(row, *, paused: bool) -> dict[str, Any]:
    if paused:
        state = "NEW_RISK_PAUSED"
    else:
        state = "SHADOW_ACTIVE" if row.shadow_active else "FOLLOWED"
    return {
        "trader": {"wallet": row.wallet_address, "display_name": row.display_label},
        "trader_state": state,
        "shadow_active": row.shadow_active,
        "new_risk_paused": paused,
        "live_authorized": False,  # always false in Day 2
        "followed_at": iso_utc(row.followed_at),
    }


def list_shadow_traders(
    connection, *, owner_id: str, follow_owner: str | None
) -> list[dict[str, Any]]:
    return [
        _serialize(row, paused=row.new_risk_paused)
        for row in _rows(connection, owner_id, follow_owner, None)
    ]


def set_new_risk_paused(
    connection,
    *,
    owner_id: str,
    follow_owner: str | None,
    wallet: str,
    paused: bool,
    client_request_id: UUID,
) -> dict[str, Any]:
    """Append a pause / resume event if the state changes; return the trader.

    The caller holds the owner's write lock (``run_idempotent``).
    """
    rows = _rows(connection, owner_id, follow_owner, wallet)
    if not rows:
        raise ShadowTraderNotFound
    row = rows[0]
    if row.new_risk_paused != paused:
        connection.execute(
            text("""
                INSERT INTO shadow_trader_pause_events
                    (owner_id, trader_candidate_id, new_risk_paused,
                     client_request_id)
                VALUES (:owner, :candidate, :paused, :request_id)
            """),
            {
                "owner": owner_id,
                "candidate": row.candidate_id,
                "paused": paused,
                "request_id": client_request_id,
            },
        )
        record_audit(
            connection,
            action=SHADOW_TRADER_PAUSED if paused else SHADOW_TRADER_RESUMED,
            target=row.wallet_address,
            actor_type="user",
            actor_id=owner_id,
            before={"new_risk_paused": row.new_risk_paused},
            after={
                "new_risk_paused": paused,
                "client_request_id": str(client_request_id),
                "execution_mode": "SHADOW",
                "trading": "disabled",
            },
        )
    return _serialize(row, paused=paused)
