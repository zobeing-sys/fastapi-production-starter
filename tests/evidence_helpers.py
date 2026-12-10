"""Synthetic critical-evidence fixtures for rolled-back PostgreSQL scenarios.

Every helper writes through the caller's connection; scenario fixtures roll
the whole transaction back, so the shared test database is never changed.
Synthetic, non-production evidence only. NO TRADING.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import text

LOCK_KEY = 74021002


def random_wallet() -> str:
    return "0x" + uuid4().hex + uuid4().hex[:8]


def neutralize_shared_state(connection) -> None:
    """Hide pre-existing shared rows inside the caller's transaction only."""
    connection.execute(text(
        "UPDATE service_incidents SET lifecycle_status = 'RESOLVED', "
        "resolved_at = now() "
        "WHERE lifecycle_status IN ('OPEN','ACKNOWLEDGED','REQUIRES_REVIEW')"
    ))
    connection.execute(text(
        "UPDATE asset_registry SET risk_state = 'RISK_UNKNOWN' "
        "WHERE risk_state = 'RISK_NORMAL'"
    ))
    connection.execute(text("DELETE FROM trader_watchlist"))
    connection.execute(text("DELETE FROM wallet_source_evidence"))
    connection.execute(text("DELETE FROM critical_evidence_checks"))
    connection.execute(text("DELETE FROM market_feed_freshness"))
    connection.execute(text("DELETE FROM asset_risk_category_coverage"))
    connection.execute(text("DELETE FROM signal_states"))
    connection.execute(text("DELETE FROM provider_rate_limit_status"))


def seed_verified_foundation(connection, lock_pid: int, now: datetime) -> None:
    connection.execute(text("""
        INSERT INTO worker_registry
            (id, role, instance_id, state, heartbeat_at, started_at, metadata)
        VALUES ('position-monitor-primary', 'position_monitor', 'test',
                'ACTIVE', :now, :now, CAST(:meta AS jsonb))
        ON CONFLICT (id) DO UPDATE SET
            role = EXCLUDED.role, state = EXCLUDED.state,
            heartbeat_at = EXCLUDED.heartbeat_at,
            metadata = EXCLUDED.metadata
    """), {"now": now, "meta": json.dumps({"lock_backend_pid": lock_pid})})
    connection.execute(text("""
        INSERT INTO service_health (service, state, latency_ms, detail, checked_at)
        VALUES ('position_worker', 'CONNECTED', 1, CAST('{}' AS jsonb), :now)
    """), {"now": now})


def add_monitored_wallet(
    connection,
    *,
    wallet: str | None = None,
    owner: str | None = None,
    revoked: bool = False,
) -> tuple[str, object]:
    wallet = wallet or random_wallet()
    candidate = uuid4()
    connection.execute(text("""
        INSERT INTO trader_candidates (id, wallet_address, source, display_label)
        VALUES (:id, :wallet, 'evidence_test', 'Evidence test')
    """), {"id": candidate, "wallet": wallet})
    connection.execute(text("""
        INSERT INTO trader_watchlist
            (id, owner_id, trader_candidate_id, wallet_address, status,
             slot_number, monitoring_authorized, consent_granted_at,
             consent_revoked_at)
        VALUES (:id, :owner, :candidate, :wallet, :status, :slot,
                :authorized, now(), :revoked_at)
    """), {
        "id": uuid4(),
        "owner": owner or f"evidence-owner-{uuid4().hex[:12]}",
        "candidate": candidate,
        "wallet": wallet,
        "status": "RELEASING" if revoked else "ACTIVE",
        "slot": 1,
        "authorized": not revoked,
        "revoked_at": datetime.now(UTC) if revoked else None,
    })
    return wallet, candidate


def set_wallet_evidence(
    connection,
    wallet: str,
    now: datetime,
    *,
    success_age: float | None = 2,
    source_skew: float = 0,
    reconciliation: str = "VERIFIED",
    reconciliation_age: float = 2,
) -> None:
    success = now - timedelta(seconds=success_age) if success_age is not None else None
    source_time = (
        success - timedelta(seconds=source_skew) if success is not None else None
    )
    checked = now - timedelta(seconds=reconciliation_age)
    connection.execute(text("""
        INSERT INTO wallet_source_evidence
            (wallet_address, last_attempt_at, last_success_at, last_source_time,
             reconciliation_status, reconciliation_method,
             reconciliation_checked_at, mismatch_detected_at, updated_at)
        VALUES (:wallet, :success, :success, :source_time, :status,
                'CONTINUOUS_SNAPSHOT', :checked,
                CASE WHEN :status = 'MISMATCH' THEN CAST(:checked AS timestamptz)
                END, :now)
        ON CONFLICT (wallet_address) DO UPDATE SET
            last_success_at = EXCLUDED.last_success_at,
            last_source_time = EXCLUDED.last_source_time,
            reconciliation_status = EXCLUDED.reconciliation_status,
            reconciliation_checked_at = EXCLUDED.reconciliation_checked_at,
            mismatch_detected_at = EXCLUDED.mismatch_detected_at
    """), {"wallet": wallet, "success": success, "source_time": source_time,
           "status": reconciliation, "checked": checked, "now": now})


def set_check(
    connection,
    key: str,
    now: datetime,
    *,
    status: str,
    age: float = 2,
    measurement: dict | None = None,
) -> None:
    stamp = now - timedelta(seconds=age)
    connection.execute(text("""
        INSERT INTO critical_evidence_checks
            (evidence_key, status, producer, checked_at, last_success_at,
             measurement, updated_at)
        VALUES (:key, :status, 'test', :stamp, :stamp,
                CAST(:measurement AS jsonb), :stamp)
        ON CONFLICT (evidence_key) DO UPDATE SET
            status = EXCLUDED.status, checked_at = EXCLUDED.checked_at,
            measurement = EXCLUDED.measurement
    """), {"key": key, "status": status, "stamp": stamp,
           "measurement": json.dumps(measurement or {"offset_ms": 3,
                                                     "uncertainty_ms": 20})})


def add_position(connection, candidate, wallet: str, asset: str) -> None:
    connection.execute(text("""
        INSERT INTO trader_position_snapshots
            (id, trader_candidate_id, wallet_address, asset, side, size,
             entry_price, source, observed_at)
        VALUES (:id, :candidate, :wallet, :asset, 'LONG', :size, :price,
                'hyperliquid', now())
    """), {"id": uuid4(), "candidate": candidate, "wallet": wallet,
           "asset": asset, "size": Decimal("1"), "price": Decimal("10")})


def add_registry_asset(
    connection,
    asset: str,
    *,
    risk_state: str = "RISK_UNKNOWN",
    evaluated_age: float | None = None,
    now: datetime | None = None,
) -> None:
    now = now or datetime.now(UTC)
    evaluated = (
        now - timedelta(seconds=evaluated_age) if evaluated_age is not None else None
    )
    connection.execute(text("""
        INSERT INTO asset_registry
            (id, asset_symbol, market_identifier, authorization_state,
             risk_state, risk_coverage, risk_categories, last_risk_evaluated_at)
        VALUES (:id, :symbol, :market, 'SHADOW_ONLY', :risk,
                CAST('{"status":"RISK_COVERAGE_INCOMPLETE"}' AS JSON),
                CAST('[]' AS JSON), :evaluated)
        ON CONFLICT (market_identifier) DO UPDATE SET
            risk_state = EXCLUDED.risk_state,
            last_risk_evaluated_at = EXCLUDED.last_risk_evaluated_at,
            risk_recheck_at = NULL
    """), {"id": uuid4(), "symbol": asset.upper(),
           "market": f"hyperliquid-perp:{asset}", "risk": risk_state,
           "evaluated": evaluated})


def set_feed(
    connection,
    now: datetime,
    *,
    feed_key: str = "hyperliquid_ws:allMids",
    message_age: float | None = 2,
    published_age: float = 2,
    socket_state: str = "CONNECTED",
) -> None:
    last_message = (
        now - timedelta(seconds=message_age) if message_age is not None else None
    )
    connection.execute(text("""
        INSERT INTO market_feed_freshness
            (feed_key, source, channel, producer, socket_state,
             last_message_at, message_count, last_published_at)
        VALUES (:key, 'hyperliquid_ws', 'allMids', 'test', :socket,
                :last_message, 10, :published)
        ON CONFLICT (feed_key) DO UPDATE SET
            socket_state = EXCLUDED.socket_state,
            last_message_at = EXCLUDED.last_message_at,
            last_published_at = EXCLUDED.last_published_at
    """), {"key": feed_key, "socket": socket_state, "last_message": last_message,
           "published": now - timedelta(seconds=published_age)})


def set_category_coverage(
    connection,
    asset: str,
    now: datetime,
    *,
    categories=None,
    status: str = "VERIFIED",
    verified_age: float = 60,
    ttl: float = 3600,
) -> None:
    from app.models.asset_registry import RISK_CATEGORIES

    asset_id = connection.execute(text(
        "SELECT id FROM asset_registry WHERE market_identifier = :m"
    ), {"m": f"hyperliquid-perp:{asset}"}).scalar_one()
    verified = now - timedelta(seconds=verified_age)
    for category in categories or RISK_CATEGORIES:
        connection.execute(text("""
            INSERT INTO asset_risk_category_coverage
                (asset_registry_id, risk_category, status, source,
                 verified_at, expires_at, recorded_by)
            VALUES (:asset, :category, :status, :source, :verified, :expires,
                    'test')
            ON CONFLICT (asset_registry_id, risk_category) DO UPDATE SET
                status = EXCLUDED.status, source = EXCLUDED.source,
                verified_at = EXCLUDED.verified_at,
                expires_at = EXCLUDED.expires_at
        """), {
            "asset": asset_id, "category": category, "status": status,
            "source": "test-source" if status == "VERIFIED" else None,
            "verified": verified if status == "VERIFIED" else None,
            "expires": verified + timedelta(seconds=ttl)
            if status == "VERIFIED" else None,
        })


def seed_all_verified(connection, now: datetime) -> str:
    """One monitored quiet wallet (no positions) with all evidence verified."""
    set_feed(connection, now)
    wallet, _ = add_monitored_wallet(connection)
    set_wallet_evidence(connection, wallet, now)
    set_check(connection, "clock", now, status="VERIFIED")
    set_check(connection, "asset_risk", now, status="AVAILABLE",
              measurement={"observed_assets": 0})
    return wallet
