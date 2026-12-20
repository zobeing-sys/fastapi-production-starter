"""Continuous evidence collector for the Prompt 2 runtime campaign.

Runs as a temporary service next to the backend (same private network,
same database), so that nobody has to hold the database URL or the
service token on a laptop. Every CAMPAIGN_INTERVAL_SECONDS it takes one
snapshot with the same read-only queries as capture_evidence and prints
it as one log line:

    CAMPAIGN_SNAPSHOT {"seq": 12, "captured_at": ..., ...}

The campaign operator reads these lines back from the service logs.

Each line is a digest: audit events keep their id, action, actor, target
and time (not the before/after payloads), and every other row keeps all
its columns. Lines stay small enough for the log pipeline.

Without CAMPAIGN_WALLET, the collector prints the cached leaderboard
wallets once (CAMPAIGN_CANDIDATES) and keeps reporting health only, so
the campaign wallet can be chosen first.

Environment:
- DATABASE_URL (or EVIDENCE_DATABASE_URL): read every query in a READ ONLY
  transaction; the URL is never printed;
- BACKEND_SERVICE_TOKEN and CAMPAIGN_API_URL: for GET /health/trading;
- CAMPAIGN_WALLET, CAMPAIGN_SINCE (ISO time with timezone),
  CAMPAIGN_INTERVAL_SECONDS (default 30, minimum 5).

FOLLOW != MONITORING != TRADING. It never writes, signs or orders.
"""

from __future__ import annotations

import json
import os
import signal
import sys
import time
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from scripts.campaign.capture_evidence import (
    WALLET_PATTERN,
    capture_database,
    capture_health,
    json_default,
    utc_now,
)

AUDIT_KEYS = ("id", "actor_type", "actor_id", "action", "target", "occurred_at")
CANDIDATES_QUERY = (
    "SELECT wallet_address, display_label, last_seen_at FROM trader_candidates "
    "ORDER BY last_seen_at DESC, wallet_address LIMIT 100"
)
STOP = False


def _request_stop(*_args: Any) -> None:
    global STOP
    STOP = True


def database_url(environ: dict[str, str]) -> str | None:
    return environ.get("EVIDENCE_DATABASE_URL") or environ.get("DATABASE_URL")


def digest_database(database: dict[str, Any]) -> dict[str, Any]:
    """Drop audit payloads; keep every other row whole."""
    if not database.get("ok"):
        return database
    tables = dict(database["tables"])
    audit = tables.get("audit_events")
    if audit is not None:
        tables["audit_events"] = {
            "rows": [{k: row.get(k) for k in AUDIT_KEYS} for row in audit["rows"]],
            "truncated": audit["truncated"],
        }
    return {"ok": True, "tables": tables}


def list_candidates(url: str | None) -> dict[str, Any]:
    if not url:
        return {"ok": False, "error": "DATABASE_URL is not set"}
    engine = sa.create_engine(
        url, pool_pre_ping=True, connect_args={"connect_timeout": 5}
    )
    try:
        with engine.connect() as connection:
            connection.execute(sa.text("SET TRANSACTION READ ONLY"))
            rows = [
                dict(r)
                for r in connection.execute(sa.text(CANDIDATES_QUERY)).mappings()
            ]
            connection.rollback()
        return {"ok": True, "rows": rows}
    except sa.exc.SQLAlchemyError as exc:
        return {"ok": False, "error": type(exc).__name__}
    finally:
        engine.dispose()


def take_snapshot(seq: int, environ: dict[str, str]) -> dict[str, Any]:
    wallet = (environ.get("CAMPAIGN_WALLET") or "").strip().lower()
    since_raw = (environ.get("CAMPAIGN_SINCE") or "").strip()
    since = (
        datetime.fromisoformat(since_raw.replace("Z", "+00:00")) if since_raw else None
    )
    snapshot: dict[str, Any] = {
        "seq": seq,
        "captured_at": utc_now(),
        "wallet": wallet or None,
        "since": since.isoformat() if since else None,
        "trading": "disabled",
        "health_trading": capture_health(
            environ.get("CAMPAIGN_API_URL", ""), environ.get("BACKEND_SERVICE_TOKEN")
        ),
    }
    if wallet and since:
        snapshot["database"] = digest_database(
            capture_database(database_url(environ), wallet, since)
        )
    snapshot["completed_at"] = utc_now()
    return snapshot


def emit(tag: str, payload: dict[str, Any]) -> None:
    print(
        f"{tag} " + json.dumps(payload, default=json_default, separators=(",", ":")),
        flush=True,
    )


def validate(environ: dict[str, str]) -> str | None:
    wallet = (environ.get("CAMPAIGN_WALLET") or "").strip()
    if wallet and not WALLET_PATTERN.fullmatch(wallet):
        return "CAMPAIGN_WALLET must be a 0x-prefixed 40-hex address"
    since = (environ.get("CAMPAIGN_SINCE") or "").strip()
    if since:
        try:
            parsed = datetime.fromisoformat(since.replace("Z", "+00:00"))
        except ValueError:
            return "CAMPAIGN_SINCE must be an ISO time"
        if parsed.tzinfo is None:
            return "CAMPAIGN_SINCE must carry a timezone"
    if wallet and not since:
        return "CAMPAIGN_SINCE is required with CAMPAIGN_WALLET"
    return None


def interval(environ: dict[str, str]) -> int:
    try:
        return max(5, int(environ.get("CAMPAIGN_INTERVAL_SECONDS", "30")))
    except ValueError:
        return 30


def main() -> int:
    environ = dict(os.environ)
    error = validate(environ)
    if error:
        print(f"collector: {error}", file=sys.stderr, flush=True)
        return 2
    signal.signal(signal.SIGTERM, _request_stop)
    signal.signal(signal.SIGINT, _request_stop)
    if not environ.get("CAMPAIGN_WALLET"):
        emit("CAMPAIGN_CANDIDATES", list_candidates(database_url(environ)))
    period = interval(environ)
    seq = 0
    while not STOP:
        started = time.monotonic()
        seq += 1
        emit("CAMPAIGN_SNAPSHOT", take_snapshot(seq, environ))
        deadline = started + period
        while not STOP and time.monotonic() < deadline:
            time.sleep(min(0.5, max(0.0, deadline - time.monotonic())))
    print(f"collector stopped at {datetime.now(UTC).isoformat()}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
