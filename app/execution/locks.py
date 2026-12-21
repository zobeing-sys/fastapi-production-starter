"""Execution lock and single financial worker (Prompt 4 Sections 13 and 14).

``acquire_execution_lock`` takes a durable lock on one financial intent,
keyed by execution intent, account, asset and copy relationship. A second
worker cannot take it until the holder releases it or it expires.

``acquire_worker_lease`` gives one account a single authoritative Testnet
financial worker. Another instance takes over only after the lease expires
(the holder stopped renewing it); a passive watchdog can read the lease.
Both use row upserts that only succeed when the row is free or expired, so
the database decides the winner.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import text

from app.execution.environment import require_testnet


def execution_lock_key(execution_intent_id: UUID, account_id: UUID, asset: str,
                       copy_relationship_id: UUID | None) -> str:
    return (
        f"TESTNET:{account_id}:{asset.upper()}:"
        f"{copy_relationship_id or '-'}:{execution_intent_id}"
    )


def acquire_execution_lock(connection, *, execution_intent_id: UUID,
                           account_id: UUID, asset: str,
                           copy_relationship_id: UUID | None, holder: str,
                           now: datetime, ttl: timedelta,
                           environment: str = "TESTNET") -> bool:
    env = require_testnet(environment)
    key = execution_lock_key(execution_intent_id, account_id, asset,
                             copy_relationship_id)
    row = connection.execute(
        text("""
            INSERT INTO execution_locks
                (lock_key, environment, execution_intent_id, account_id, asset,
                 copy_relationship_id, holder, acquired_at, expires_at)
            VALUES (:key, :env, :intent, :account, :asset, :rel, :holder,
                    :now, :expires)
            ON CONFLICT (lock_key) DO UPDATE SET
                holder = EXCLUDED.holder,
                acquired_at = EXCLUDED.acquired_at,
                expires_at = EXCLUDED.expires_at
            WHERE execution_locks.expires_at <= EXCLUDED.acquired_at
               OR execution_locks.holder = EXCLUDED.holder
            RETURNING holder
        """),
        {"key": key, "env": env.value, "intent": execution_intent_id,
         "account": account_id, "asset": asset.upper(),
         "rel": copy_relationship_id, "holder": holder, "now": now,
         "expires": now + ttl},
    ).scalar_one_or_none()
    return row == holder


def release_execution_lock(connection, *, execution_intent_id: UUID,
                           account_id: UUID, asset: str,
                           copy_relationship_id: UUID | None, holder: str) -> bool:
    key = execution_lock_key(execution_intent_id, account_id, asset,
                             copy_relationship_id)
    result = connection.execute(
        text("DELETE FROM execution_locks WHERE lock_key = :key AND holder = :holder"),
        {"key": key, "holder": holder},
    )
    return result.rowcount == 1


def acquire_worker_lease(connection, *, account_id: UUID, holder: str,
                         now: datetime, ttl: timedelta,
                         environment: str = "TESTNET") -> bool:
    """Acquire or renew the lease; False while another live holder owns it."""
    env = require_testnet(environment)
    row = connection.execute(
        text("""
            INSERT INTO financial_worker_leases
                (environment, account_id, holder, acquired_at, heartbeat_at,
                 expires_at)
            VALUES (:env, :account, :holder, :now, :now, :expires)
            ON CONFLICT (environment, account_id) DO UPDATE SET
                holder = EXCLUDED.holder,
                acquired_at = CASE
                    WHEN financial_worker_leases.holder = EXCLUDED.holder
                    THEN financial_worker_leases.acquired_at
                    ELSE EXCLUDED.acquired_at END,
                heartbeat_at = EXCLUDED.heartbeat_at,
                expires_at = EXCLUDED.expires_at
            WHERE financial_worker_leases.holder = EXCLUDED.holder
               OR financial_worker_leases.expires_at <= EXCLUDED.heartbeat_at
            RETURNING holder
        """),
        {"env": env.value, "account": account_id, "holder": holder, "now": now,
         "expires": now + ttl},
    ).scalar_one_or_none()
    return row == holder


def lease_holder(connection, account_id: UUID, now: datetime,
                 environment: str = "TESTNET") -> str | None:
    """Passive watchdog read: the live holder, or None if expired or absent."""
    return connection.execute(
        text("""
            SELECT holder FROM financial_worker_leases
            WHERE environment = :env AND account_id = :account
              AND expires_at > :now
        """),
        {"env": require_testnet(environment).value, "account": account_id,
         "now": now},
    ).scalar_one_or_none()


def release_worker_lease(connection, *, account_id: UUID, holder: str,
                         environment: str = "TESTNET") -> bool:
    """Give the lease up at once; only its holder can."""
    result = connection.execute(
        text("""
            DELETE FROM financial_worker_leases
            WHERE environment = :env AND account_id = :account
              AND holder = :holder
        """),
        {"env": require_testnet(environment).value, "account": account_id,
         "holder": holder},
    )
    return result.rowcount == 1
