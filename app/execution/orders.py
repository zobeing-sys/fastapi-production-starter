"""Client order identity and unknown order results (Prompt 4 Sections 15, 16).

Each financial Execution Intent gets one stable client order id (Hyperliquid
``cloid``: 0x + 32 hex characters), derived from the environment and the
intent id. A retry of the same intent therefore carries the same id, and the
exchange can identify a duplicate.

When a submission result is uncertain (timeout, lost response, connection
reset, worker crash, ambiguous answer) the order is marked
ORDER_STATUS_UNKNOWN. It is never resent blindly: ``may_submit`` refuses it
until ``resolve_unknown`` has checked order status, fills, the account
position, the client order reference and the intent, and confirmed
non-execution.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import text

from app.execution.environment import require_testnet
from app.services.audit_journal import record_audit

ORDER_STATUS_UNKNOWN = "ORDER_STATUS_UNKNOWN"
CONFIRMED_NOT_EXECUTED = "CONFIRMED_NOT_EXECUTED"
UNKNOWN_REASONS = frozenset({
    "TIMEOUT", "LOST_RESPONSE", "CONNECTION_RESET", "WORKER_CRASH",
    "UNCERTAIN_RESPONSE",
})
SUBMITTABLE = frozenset({"PREPARED", CONFIRMED_NOT_EXECUTED})


class OrderNotSubmittable(RuntimeError):
    """The order must not be (re)submitted in its current status."""


def client_order_id(environment: str, execution_intent_id: UUID) -> str:
    env = require_testnet(environment)
    digest = hashlib.sha256(f"{env.value}:{execution_intent_id}".encode()).hexdigest()
    return "0x" + digest[:32]


def register_order(connection, *, execution_intent_id: UUID, event_type: str,
                   source_event_id: UUID, account_id: UUID, asset: str,
                   copy_relationship_id: UUID | None,
                   environment: str = "TESTNET") -> dict[str, Any]:
    """Create the order identity once; a repeat returns the same row."""
    env = require_testnet(environment)
    cloid = client_order_id(env.value, execution_intent_id)
    connection.execute(
        text("""
            INSERT INTO execution_orders
                (environment, execution_intent_id, client_order_id, event_type,
                 source_event_id, copy_relationship_id, account_id, asset)
            VALUES (:env, :intent, :cloid, :event, :source, :rel, :account,
                    :asset)
            ON CONFLICT (environment, execution_intent_id) DO NOTHING
        """),
        {"env": env.value, "intent": execution_intent_id, "cloid": cloid,
         "event": event_type, "source": source_event_id,
         "rel": copy_relationship_id, "account": account_id,
         "asset": asset.upper()},
    )
    return dict(connection.execute(
        text("""
            SELECT order_id, environment, execution_intent_id, client_order_id,
                   event_type, source_event_id, copy_relationship_id, status,
                   created_at
            FROM execution_orders
            WHERE environment = :env AND execution_intent_id = :intent
        """),
        {"env": env.value, "intent": execution_intent_id},
    ).mappings().one())


def _status(connection, cloid: str, *, lock: bool = False) -> str | None:
    suffix = " FOR UPDATE" if lock else ""
    return connection.execute(
        text("SELECT status FROM execution_orders WHERE client_order_id = :c"
             + suffix),
        {"c": cloid},
    ).scalar_one_or_none()


def may_submit(connection, cloid: str) -> None:
    status = _status(connection, cloid, lock=True)
    if status is None:
        raise OrderNotSubmittable("Unknown client order id")
    if status not in SUBMITTABLE:
        raise OrderNotSubmittable(f"Order status {status} must not be submitted")


def mark_unknown(connection, cloid: str, reason: str, now: datetime) -> None:
    if reason not in UNKNOWN_REASONS:
        raise ValueError(f"Unknown reason {reason!r}")
    result = connection.execute(
        text("""
            UPDATE execution_orders
            SET status = 'ORDER_STATUS_UNKNOWN', unknown_since = :now,
                unknown_reason = :reason, updated_at = :now
            WHERE client_order_id = :c
              AND status IN ('PREPARED', 'SUBMITTED', 'CONFIRMED_NOT_EXECUTED')
        """),
        {"c": cloid, "reason": reason, "now": now},
    )
    if result.rowcount != 1:
        raise OrderNotSubmittable("Order cannot become ORDER_STATUS_UNKNOWN now")
    record_audit(connection, action="ORDER_STATUS_UNKNOWN", target=cloid,
                 after={"environment": "TESTNET", "reason": reason})


@dataclass(frozen=True)
class ExchangeEvidence:
    """What the exchange and the account show for one client order id.

    ``order_status`` is the exchange's answer for the cloid ("unknownOid"
    when the exchange has no such order). ``filled_size`` is the total size
    filled under that cloid. ``position_changed`` says whether the Testnet
    account position moved in a way this order could explain; None means the
    position could not be read.
    """

    order_status: str | None
    filled_size: float | None
    position_changed: bool | None


@dataclass(frozen=True)
class Resolution:
    status: str
    retry_allowed: bool
    reason: str


def classify(evidence: ExchangeEvidence) -> Resolution:
    if (evidence.order_status is None or evidence.filled_size is None
            or evidence.position_changed is None):
        return Resolution(ORDER_STATUS_UNKNOWN, False, "evidence_incomplete")
    if evidence.order_status == "unknownOid":
        if evidence.filled_size == 0 and not evidence.position_changed:
            return Resolution(CONFIRMED_NOT_EXECUTED, True, "non_execution_confirmed")
        return Resolution(ORDER_STATUS_UNKNOWN, False, "evidence_contradictory")
    mapping = {
        "filled": "FILLED",
        "open": "PARTIALLY_FILLED" if evidence.filled_size > 0 else "RESTING",
        "canceled": "CANCELLED",
        "rejected": "REJECTED",
    }
    status = mapping.get(evidence.order_status)
    if status is None:
        return Resolution(ORDER_STATUS_UNKNOWN, False, "order_status_unrecognised")
    if status in ("CANCELLED", "REJECTED") and evidence.filled_size > 0:
        status = "PARTIALLY_FILLED"
    return Resolution(status, False, "exchange_reported")


def resolve_unknown(connection, cloid: str, evidence: ExchangeEvidence,
                    now: datetime) -> Resolution:
    """Apply the evidence to an ORDER_STATUS_UNKNOWN order."""
    if _status(connection, cloid, lock=True) != ORDER_STATUS_UNKNOWN:
        raise OrderNotSubmittable("Order is not ORDER_STATUS_UNKNOWN")
    resolution = classify(evidence)
    detail = {
        "order_status": evidence.order_status,
        "filled_size": evidence.filled_size,
        "position_changed": evidence.position_changed,
        "reason": resolution.reason,
    }
    if resolution.status != ORDER_STATUS_UNKNOWN:
        connection.execute(
            text("""
                UPDATE execution_orders
                SET status = :status, resolution = CAST(:detail AS jsonb),
                    updated_at = :now
                WHERE client_order_id = :c
            """),
            {"status": resolution.status, "detail": json.dumps(detail), "now": now,
             "c": cloid},
        )
    record_audit(connection, action="ORDER_STATUS_UNKNOWN_RESOLUTION",
                 target=cloid,
                 after={"environment": "TESTNET", "status": resolution.status,
                        "retry_allowed": resolution.retry_allowed, **detail})
    return resolution

