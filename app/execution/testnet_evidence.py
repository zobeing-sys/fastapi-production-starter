"""Testnet evidence for the Prompt 4 re-audit (blocker B6). Read-only.

Counts what actually happened on the Testnet account over a window, from
FomoCopy's own records: mirrored Shadow fills by action and outcome, Testnet
orders by event type and status, unknown results and how they were
resolved, reconciliation results, the ledger-mismatch incident, and every
emergency control used. Nothing is estimated: a count with no record is 0,
and the report lists which Section 74 actions are still without a filled
Testnet order.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import text

# Section 74 copy actions, each needing a filled Testnet order as evidence.
REQUIRED_ACTIONS = ("OPEN", "INCREASE", "REDUCE", "FULL_CLOSE")
EMERGENCY_ACTIONS = ("TESTNET_STOP_NEW_RISK_ON", "TESTNET_STOP_NEW_RISK_OFF",
                     "TESTNET_TRADER_STOPPED", "TESTNET_TRADER_RESUMED",
                     "TESTNET_CLOSE_ALL", "TESTNET_CLOSE_AND_STOP_TRADER")


def _grouped(rows) -> dict:
    out: dict = {}
    for first, second, count in rows:
        out.setdefault(first, {})[second] = count
    return out


def evidence(connection, account_id: UUID, *, now: datetime,
             hours: int = 24) -> dict:
    since = now - timedelta(hours=hours)
    window = {"a": account_id, "since": since, "now": now}
    mirrored = connection.execute(text("""
        SELECT action, outcome, count(*) FROM testnet_mirror_records
        WHERE account_id = :a AND created_at > :since AND created_at <= :now
        GROUP BY action, outcome ORDER BY action, outcome
    """), window).all()
    skip_reasons = connection.execute(text("""
        SELECT COALESCE(reason, 'none'), count(*) FROM testnet_mirror_records
        WHERE account_id = :a AND created_at > :since AND created_at <= :now
          AND outcome <> 'SUBMITTED'
        GROUP BY 1 ORDER BY 2 DESC
    """), window).all()
    orders = connection.execute(text("""
        SELECT event_type, status, count(*) FROM execution_orders
        WHERE environment = 'TESTNET' AND account_id = :a
          AND created_at > :since AND created_at <= :now
        GROUP BY event_type, status ORDER BY event_type, status
    """), window).all()
    unknown = connection.execute(text("""
        SELECT count(*) FILTER (WHERE unknown_since IS NOT NULL),
               count(*) FILTER (WHERE status = 'ORDER_STATUS_UNKNOWN')
        FROM execution_orders
        WHERE environment = 'TESTNET' AND account_id = :a
          AND created_at > :since AND created_at <= :now
    """), window).one()
    reconciliations = connection.execute(text("""
        SELECT status, count(*), max(checked_at) FROM testnet_reconciliations
        WHERE account_id = :a AND checked_at > :since AND checked_at <= :now
        GROUP BY status ORDER BY status
    """), window).all()
    incidents = connection.execute(text("""
        SELECT lifecycle_status, count(*) FROM service_incidents
        WHERE incident_type = 'TESTNET_LEDGER_MISMATCH'
          AND last_observed_at > :since
        GROUP BY lifecycle_status
    """), window).all()
    emergency = connection.execute(text("""
        SELECT action, count(*) FROM audit_events
        WHERE action = ANY(:actions) AND target LIKE :target
          AND occurred_at > :since AND occurred_at <= :now
        GROUP BY action ORDER BY action
    """), {**window, "actions": list(EMERGENCY_ACTIONS),
           "target": f"%{account_id}%"}).all()
    by_type = _grouped(orders)
    filled = {action for action, statuses in by_type.items()
              if any(s in ("FILLED", "PARTIALLY_FILLED") for s in statuses)}
    return {
        "environment": "TESTNET",
        "account_id": str(account_id),
        "window": {"from": since.isoformat(), "to": now.isoformat(),
                   "hours": hours},
        "mirrored_fills": _grouped(mirrored),
        "not_submitted_reasons": dict(skip_reasons),
        "orders": by_type,
        "unknown_results": {"became_unknown": unknown[0],
                            "still_unknown": unknown[1]},
        "reconciliations": {status: {"count": count,
                                     "last": last.isoformat()}
                            for status, count, last in reconciliations},
        "ledger_mismatch_incidents": dict(incidents),
        "emergency_controls": dict(emergency),
        "actions_with_filled_order": sorted(filled),
        "actions_missing_evidence": [a for a in REQUIRED_ACTIONS
                                     if a not in filled],
    }
