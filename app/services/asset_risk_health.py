"""
FomoCopy V1 - Asset Risk health evidence producer.

Registers every asset currently held by a monitored wallet through the
existing Asset Registry (new rows start RISK_UNKNOWN, coverage incomplete,
and never LIVE_AUTHORIZED), runs one bounded read-only market evidence pass
(asset_risk_market_evidence, through the weighted Hyperliquid limiter), and
records whether the Asset Risk service is available.

The service is AVAILABLE only when registration succeeded and the market
evidence pass could read market data (or there was nothing to evaluate).
This producer never certifies RISK_NORMAL and never writes
authorization_state; the evidence pass may only escalate risk or lapse an
expired certification.

NO TRADING. NO SIGNING. NO ORDERS.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from datetime import UTC, datetime

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.services.asset_registry_service import register_asset
from app.services.asset_risk_coverage import ensure_category_rows
from app.services.critical_evidence import (
    MONITORED_WALLETS_SQL,
    market_identifier_for,
    utc_now,
)

LOG = logging.getLogger("fomocopy.asset_risk_health")
PRODUCER = "position-monitor-primary"


def register_observed_position_assets(
    session: Session, assets: list[str] | tuple[str, ...]
) -> dict:
    """Register observed Hyperliquid perp assets, each in its own savepoint.

    A single unregistrable asset symbol is reported, never raised, so it
    cannot roll back position observation.
    """
    registered: list[str] = []
    rows = []
    failed: list[str] = []
    for asset in sorted(set(assets)):
        try:
            with session.begin_nested():
                row = register_asset(
                    session,
                    asset_symbol=asset,
                    market_identifier=market_identifier_for(asset),
                )
            registered.append(asset)
            rows.append(row)
        except Exception as exc:
            LOG.warning(
                "Observed asset not registrable asset=%r error=%s",
                asset[:20],
                type(exc).__name__,
            )
            failed.append(asset)
    return {"registered": registered, "unregistrable": failed, "assets": rows}


def _write_check(connection, *, status: str, measurement: dict, stamp: datetime):
    connection.execute(
        text("""
            INSERT INTO critical_evidence_checks
                (evidence_key, status, producer, checked_at, last_success_at,
                 measurement, updated_at)
            VALUES ('asset_risk', :status, :producer, :stamp,
                    CASE WHEN CAST(:ok AS boolean)
                         THEN CAST(:stamp AS timestamptz) END,
                    CAST(:measurement AS jsonb), :stamp)
            ON CONFLICT (evidence_key) DO UPDATE SET
                status = EXCLUDED.status,
                producer = EXCLUDED.producer,
                checked_at = EXCLUDED.checked_at,
                last_success_at = COALESCE(
                    EXCLUDED.last_success_at,
                    critical_evidence_checks.last_success_at),
                measurement = EXCLUDED.measurement,
                updated_at = EXCLUDED.updated_at
        """),
        {
            "status": status,
            "producer": PRODUCER,
            "stamp": stamp,
            "ok": status == "AVAILABLE",
            "measurement": json.dumps(measurement),
        },
    )


_DEFAULT = object()


def run_asset_risk_check(
    factory,
    *,
    now: Callable[[], datetime] = utc_now,
    market_fetch=_DEFAULT,
    policy=None,
) -> dict:
    """Register observed assets, collect market evidence, record availability.

    market_fetch defaults to the real read-only post_info_request (weighted
    limiter); tests pass fixture payloads. None skips the market pass and
    leaves the service UNAVAILABLE (no market evidence is not availability).
    """
    from app.services.asset_risk_market_evidence import run_asset_market_evidence

    stamp = now().astimezone(UTC)
    try:
        with factory.begin() as session:
            assets = session.execute(
                text(f"""
                    SELECT DISTINCT s.asset
                    FROM trader_position_snapshots s
                    JOIN ({MONITORED_WALLETS_SQL}) m
                      ON m.wallet_address = lower(s.wallet_address)
                    ORDER BY s.asset
                """)
            ).scalars().all()
            outcome = register_observed_position_assets(session, list(assets))
            initialized = 0
            for asset in outcome["assets"]:
                initialized += ensure_category_rows(session, asset)
            measurement = {
                "observed_assets": len(assets),
                "registered": len(outcome["registered"]),
                "unregistrable": outcome["unregistrable"][:50],
                "category_rows_initialized": initialized,
            }
        if market_fetch is None:
            market = {"status": "UNAVAILABLE",
                      "reason": "market_evidence_not_configured"}
        else:
            market = run_asset_market_evidence(
                factory, now=now, policy=policy,
                fetch=None if market_fetch is _DEFAULT else market_fetch)
        measurement["market_evidence"] = {
            k: market.get(k) for k in ("status", "policy_version", "evaluated",
                                       "persisted", "meta_error", "book_failures",
                                       "outcomes", "reason")
        }
        status = "AVAILABLE" if market.get("status") == "AVAILABLE" else "UNAVAILABLE"
        with factory.begin() as session:
            _write_check(
                session.connection(),
                status=status,
                measurement=measurement,
                stamp=stamp,
            )
        return {"status": status, **measurement}
    except Exception as exc:
        LOG.exception("Asset risk evidence producer failed")
        measurement = {"error": f"{type(exc).__name__}"[:200]}
        try:
            with factory.begin() as session:
                _write_check(
                    session.connection(),
                    status="UNAVAILABLE",
                    measurement=measurement,
                    stamp=stamp,
                )
        except Exception:
            LOG.exception("Asset risk unavailability could not be persisted")
        return {"status": "UNAVAILABLE", **measurement}
