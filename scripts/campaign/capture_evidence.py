"""Capture one read-only evidence snapshot for the Prompt 2 runtime campaign.

FOLLOW != MONITORING != TRADING. This script never writes to the backend
or the database, never signs anything and never places an order.

Each run writes one JSON file:

    <out-dir>/<campaign-id>/<NN>-<step>.json

holding, at one timestamp:
- the authenticated ``GET /health/trading`` response (or the error);
- the campaign wallet's rows in trader_watchlist,
  trader_position_monitor_states, wallet_source_evidence and
  trader_position_backfills;
- every worker_registry row;
- service_incidents and audit_events observed since the campaign start.

A step where the database or the API is meant to be down is still
evidence: the failure is recorded in the file, and the run exits 0.

Secrets come only from the environment and are never written or printed:
- BACKEND_SERVICE_TOKEN: bearer token for /health/trading;
- EVIDENCE_DATABASE_URL: a read-only database URL (falls back to
  DATABASE_URL). Every query runs in a READ ONLY transaction.

Usage:

    python -m scripts.campaign.capture_evidence \\
        --api-url https://<non-production-backend> \\
        --wallet 0x... --campaign-id 2026-12-20-run1 \\
        --since 2026-12-20T10:00:00Z --step 01-consent-active
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import sqlalchemy as sa

WALLET_PATTERN = re.compile(r"^0x[0-9a-fA-F]{40}$")
STEP_PATTERN = re.compile(r"^[0-9]{2}-[a-z0-9-]{1,60}$")
CAMPAIGN_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,80}$")
HTTP_TIMEOUT_SECONDS = 10
MAX_ROWS = 500

WALLET_QUERIES: dict[str, str] = {
    "trader_watchlist": (
        "SELECT * FROM trader_watchlist WHERE lower(wallet_address) = :wallet "
        "ORDER BY id"
    ),
    "trader_position_monitor_states": (
        "SELECT * FROM trader_position_monitor_states "
        "WHERE lower(wallet_address) = :wallet ORDER BY id"
    ),
    "wallet_source_evidence": (
        "SELECT * FROM wallet_source_evidence WHERE lower(wallet_address) = :wallet"
    ),
    "trader_position_backfills": (
        "SELECT * FROM trader_position_backfills "
        "WHERE lower(source_wallet) = :wallet AND created_at >= :since "
        "ORDER BY created_at, id"
    ),
}

GLOBAL_QUERIES: dict[str, str] = {
    "worker_registry": "SELECT * FROM worker_registry ORDER BY role, instance_id",
    "service_incidents": (
        "SELECT * FROM service_incidents WHERE last_observed_at >= :since "
        "ORDER BY first_detected_at, incident_id"
    ),
    "audit_events": (
        "SELECT * FROM audit_events WHERE occurred_at >= :since "
        "ORDER BY occurred_at, id"
    ),
}


def utc_now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def parse_since(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise argparse.ArgumentTypeError("--since must carry a timezone (e.g. Z)")
    return parsed


def json_default(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, bytes | memoryview):
        return bytes(value).hex()
    return str(value)


def capture_health(api_url: str, token: str | None) -> dict[str, Any]:
    """GET /health/trading. Failures are evidence, not errors."""

    if not token:
        return {"ok": False, "error": "BACKEND_SERVICE_TOKEN is not set"}

    request = urllib.request.Request(
        api_url.rstrip("/") + "/health/trading",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
            body = response.read().decode("utf-8")
            return {
                "ok": True,
                "http_status": response.status,
                "body": json.loads(body),
            }
    except urllib.error.HTTPError as exc:
        return {"ok": False, "http_status": exc.code, "error": f"HTTP {exc.code}"}
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        return {"ok": False, "error": type(exc).__name__}


def capture_database(
    database_url: str | None, wallet: str, since: datetime
) -> dict[str, Any]:
    """Read the evidence tables in one READ ONLY transaction."""

    if not database_url:
        return {"ok": False, "error": "EVIDENCE_DATABASE_URL is not set"}

    params = {"wallet": wallet.lower(), "since": since}
    tables: dict[str, Any] = {}
    engine = sa.create_engine(
        database_url, pool_pre_ping=True, connect_args={"connect_timeout": 5}
    )
    try:
        with engine.connect() as connection:
            connection.execute(sa.text("SET TRANSACTION READ ONLY"))
            for name, query in {**WALLET_QUERIES, **GLOBAL_QUERIES}.items():
                rows = connection.execute(sa.text(query), params).mappings()
                fetched = [dict(row) for row in rows.fetchmany(MAX_ROWS + 1)]
                tables[name] = {
                    "rows": fetched[:MAX_ROWS],
                    "truncated": len(fetched) > MAX_ROWS,
                }
            connection.rollback()
        return {"ok": True, "tables": tables}
    except sa.exc.SQLAlchemyError as exc:
        # Never echo the URL: the driver message can contain the host.
        return {"ok": False, "error": type(exc).__name__}
    finally:
        engine.dispose()


def build_snapshot(args: argparse.Namespace, environ: dict[str, str]) -> dict[str, Any]:
    database_url = environ.get("EVIDENCE_DATABASE_URL") or environ.get("DATABASE_URL")
    captured_at = utc_now()
    return {
        "campaign_id": args.campaign_id,
        "step": args.step,
        "note": args.note,
        "wallet": args.wallet.lower(),
        "since": args.since.isoformat(),
        "captured_at": captured_at,
        "trading": "disabled",
        "health_trading": capture_health(
            args.api_url, environ.get("BACKEND_SERVICE_TOKEN")
        ),
        "database": capture_database(database_url, args.wallet, args.since),
        "completed_at": utc_now(),
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--api-url", required=True)
    parser.add_argument("--wallet", required=True)
    parser.add_argument("--campaign-id", required=True)
    parser.add_argument("--since", required=True, type=parse_since)
    parser.add_argument("--step", required=True, help="NN-label, e.g. 03-postgres-down")
    parser.add_argument("--note", default="")
    parser.add_argument("--out-dir", default="evidence/prompt2-campaign")
    args = parser.parse_args(argv)
    if not WALLET_PATTERN.fullmatch(args.wallet):
        parser.error("--wallet must be a 0x-prefixed 40-hex address")
    if not STEP_PATTERN.fullmatch(args.step):
        parser.error("--step must look like 03-postgres-down")
    if not CAMPAIGN_PATTERN.fullmatch(args.campaign_id):
        parser.error("--campaign-id may hold only letters, digits, '.', '_' and '-'")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    snapshot = build_snapshot(args, dict(os.environ))
    target = Path(args.out_dir) / args.campaign_id / f"{args.step}.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        print(f"refusing to overwrite {target}", file=sys.stderr)
        return 2
    target.write_text(json.dumps(snapshot, indent=2, default=json_default) + "\n")

    health = snapshot["health_trading"]
    body = health.get("body") or {}
    print(f"wrote {target}")
    print(
        "health: "
        + (
            f"status={body.get('status')} global={body.get('global_health_state')} "
            f"db={body.get('database_status')} "
            f"worker={body.get('position_worker_state')} "
            f"new_risk={body.get('new_risk_gate')}"
            if health.get("ok")
            else f"unavailable ({health.get('error')})"
        )
    )
    database = snapshot["database"]
    if database.get("ok"):
        watch = database["tables"]["trader_watchlist"]["rows"]
        print(
            "watchlist: " + (", ".join(str(r.get("status")) for r in watch) or "no row")
        )
    else:
        print(f"database: unavailable ({database.get('error')})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
