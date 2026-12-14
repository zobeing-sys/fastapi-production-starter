"""Capital configuration persistence (append-only, SHADOW only).

A change of capital is a new row; existing rows and the Shadow positions
sized from them are never rewritten (Prompt 3 Sections 7 and 9). The
current configuration is the latest ``effective_from`` for the owner.
"""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import text

from app.decision.capital import CapitalConfigInput, CapitalSnapshot, derive
from app.decision.policy import CapitalPolicy, register_policies


def insert_capital_configuration(
    connection, owner_id: str, config: CapitalConfigInput, *, actor: str
) -> tuple[UUID, CapitalSnapshot]:
    if not owner_id or len(owner_id) > 50:
        raise ValueError("owner_id must be 1-50 characters")
    if not actor:
        raise ValueError("actor is required")
    policy = CapitalPolicy()
    snapshot = derive(config, policy)  # refuses unapproved setups before the DB does
    register_policies(connection)
    configuration_id = connection.execute(
        text("""
        INSERT INTO capital_configurations
            (owner_id, authorized_trading_capital, allocation_mode, allocation_units,
             reserve_units, fallback_max_pct, max_simultaneous_positions, auto_profile,
             capital_policy_version, created_by_actor)
        VALUES (:owner, :atc, :mode, :units, :reserve, :fallback, :max_positions,
                :profile, :version, :actor)
        RETURNING id
    """),
        {
            "owner": owner_id,
            "atc": snapshot.authorized_trading_capital,
            "mode": snapshot.allocation_mode,
            "units": snapshot.allocation_units,
            "reserve": snapshot.reserve_units,
            "fallback": policy.fallback_max_pct,
            "max_positions": snapshot.max_positions,
            "profile": snapshot.auto_profile,
            "version": snapshot.capital_policy_version,
            "actor": actor,
        },
    ).scalar_one()
    return configuration_id, snapshot


def current_capital_configuration(
    connection, owner_id: str
) -> tuple[UUID, CapitalSnapshot] | None:
    row = connection.execute(
        text("""
        SELECT id, authorized_trading_capital, allocation_mode, allocation_units,
               auto_profile
        FROM capital_configurations
        WHERE owner_id = :owner
        ORDER BY effective_from DESC, created_at DESC, id DESC
        LIMIT 1
    """),
        {"owner": owner_id},
    ).one_or_none()
    if row is None:
        return None
    return row.id, derive(
        CapitalConfigInput(
            authorized_trading_capital=row.authorized_trading_capital,
            allocation_mode=row.allocation_mode,
            allocation_units=row.allocation_units,
            auto_profile=row.auto_profile,
        )
    )
