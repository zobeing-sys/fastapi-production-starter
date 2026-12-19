"""Accepted / rejected Opportunity ledger (Shadow API contract 3.7). Read-only.

One item per primary OPEN decision of the owner. Scores, predictions and copy
claims are deliberately not returned: the scoring policy is PROVISIONAL.

SHADOW ONLY. NO TRADING.
"""

from __future__ import annotations

import base64
import binascii
import re
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_DOWN, Decimal
from typing import Any

from sqlalchemy import text

from app.core.shadow_api import iso_utc
from app.decision.reasons import ALL_STORED_CODES
from app.decision.versions import MASTER_VERSION_KEYS

DEFAULT_LIMIT = 20
MAX_LIMIT = 100
PARAMETERS = ("outcome", "reason", "from", "to", "limit", "cursor")
CENT = Decimal("0.01")


class InvalidOpportunityQuery(ValueError):
    """Names the invalid parameter; never echoes the value."""


@dataclass(frozen=True)
class OpportunityQuery:
    outcome: str | None = None
    reason: str | None = None
    start: datetime | None = None  # inclusive
    end: datetime | None = None  # exclusive
    limit: int = DEFAULT_LIMIT
    before_sequence: int | None = None


def _timestamp(name: str, value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise InvalidOpportunityQuery(name) from None
    if parsed.tzinfo is None:
        raise InvalidOpportunityQuery(name)
    return parsed


def encode_cursor(sequence: int) -> str:
    return base64.urlsafe_b64encode(f"v1:{sequence}".encode()).decode().rstrip("=")


def _decode_cursor(value: str) -> int:
    try:
        raw = base64.b64decode(
            value + "=" * (-len(value) % 4), altchars=b"-_", validate=True
        ).decode("ascii")
    except (binascii.Error, ValueError):
        raise InvalidOpportunityQuery("cursor") from None
    match = re.fullmatch(r"v1:([0-9]{1,18})", raw)
    if match is None:
        raise InvalidOpportunityQuery("cursor")
    return int(match[1])


decode_cursor = _decode_cursor  # shared by the pending entries list (3.4)


def parse_query(items: list[tuple[str, str]]) -> OpportunityQuery:
    """Strict. An empty value means "no filter"; unknown names are ignored."""
    values: dict[str, str] = {}
    for name, value in items:
        if name not in PARAMETERS:
            continue
        if name in values:
            raise InvalidOpportunityQuery(name)
        values[name] = value
    values = {k: v for k, v in values.items() if v != ""}

    outcome, reason = values.get("outcome"), values.get("reason")
    if outcome not in (None, "ACCEPTED", "REJECTED"):
        raise InvalidOpportunityQuery("outcome")
    if reason is not None and reason not in ALL_STORED_CODES:
        raise InvalidOpportunityQuery("reason")
    start = _timestamp("from", values["from"]) if "from" in values else None
    end = _timestamp("to", values["to"]) if "to" in values else None
    if start and end and start >= end:
        raise InvalidOpportunityQuery("to")
    limit = DEFAULT_LIMIT
    if "limit" in values:
        if not re.fullmatch(r"[0-9]{1,3}", values["limit"]):
            raise InvalidOpportunityQuery("limit")
        limit = int(values["limit"])
        if not 1 <= limit <= MAX_LIMIT:
            raise InvalidOpportunityQuery("limit")
    cursor = _decode_cursor(values["cursor"]) if "cursor" in values else None
    return OpportunityQuery(outcome, reason, start, end, limit, cursor)


def _money(value) -> str:
    return str(Decimal(value).quantize(CENT, rounding=ROUND_DOWN))


def _sizing(row) -> dict[str, Any]:
    """Money in cents, rounded down; ``rounding`` is null without an order."""
    order = row.sizing
    accepted = row.decision_outcome == "ACCEPTED" and order is not None
    return {
        "target_notional": _money(row.requested_notional),
        "final_notional": _money(order["notional"]) if accepted else "0.00",
        "rounding": None
        if order is None
        else {
            "szDecimals": order["szDecimals"],
            "size": order["size"],
            "price": order["price"],
            "direction": "DOWN",
        },
    }


def list_opportunities(
    connection, owner_id: str, query: OpportunityQuery
) -> dict[str, Any]:
    rows = connection.execute(
        text(f"""
            SELECT i.execution_intent_id, i.decision_sequence, i.t2_decided_at,
                   i.source_wallet, c.display_label, i.asset, i.direction,
                   i.decision_outcome, i.reject_reason_code, i.requested_notional,
                   i.sizing, i.live_eligible, i.live_ineligible_reasons,
                   {", ".join(f"i.{key}" for key in MASTER_VERSION_KEYS)}
            FROM execution_intents i
            JOIN capital_configurations k ON k.id = i.capital_configuration_id
            JOIN trader_position_events e ON e.id = i.source_event_id
            JOIN trader_candidates c ON c.id = e.trader_candidate_id
            WHERE k.owner_id = :owner
              AND i.normalized_event_type = 'OPEN' AND i.parent_intent_id IS NULL
              AND (CAST(:outcome AS text) IS NULL OR i.decision_outcome = :outcome)
              AND (CAST(:reason AS text) IS NULL OR i.reject_reason_code = :reason)
              AND (CAST(:start AS timestamptz) IS NULL OR i.t2_decided_at >= :start)
              AND (CAST(:end AS timestamptz) IS NULL OR i.t2_decided_at < :end)
              AND (CAST(:before AS bigint) IS NULL OR i.decision_sequence < :before)
            ORDER BY i.decision_sequence DESC
            LIMIT :limit
        """),
        {
            "owner": owner_id,
            "outcome": query.outcome,
            "reason": query.reason,
            "start": query.start,
            "end": query.end,
            "before": query.before_sequence,
            "limit": query.limit + 1,
        },
    ).all()
    page = rows[: query.limit]
    items = [
        {
            "execution_intent_id": str(row.execution_intent_id),
            "decision_timestamp": iso_utc(row.t2_decided_at),
            "trader": {"wallet": row.source_wallet, "display_name": row.display_label},
            "asset": row.asset,
            "direction": row.direction,
            "outcome": row.decision_outcome,
            "reject_reason_code": row.reject_reason_code,
            "sizing": _sizing(row),
            **{key: getattr(row, key) for key in MASTER_VERSION_KEYS},
            "live_eligible": row.live_eligible,
            "live_ineligible_reasons": list(row.live_ineligible_reasons),
        }
        for row in page
    ]
    more = len(rows) > query.limit
    return {
        "items": items,
        "next_cursor": encode_cursor(page[-1].decision_sequence) if more else None,
    }
