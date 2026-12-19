"""Shadow positions for the Shadow API (contract 3.8). Read-only. SHADOW ONLY.

Every amount comes from the Shadow executor's ledger (B4); nothing is
recomputed here. Fills are always labelled SIMULATED and never live.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_DOWN, Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import text

from app.core.shadow_api import iso_utc
from app.decision.reasons import EXIT_BELOW_MINIMUM_UNVERIFIED, LIVE_NOT_AUTHORIZED_DAY2
from app.services.shadow_opportunities import (
    DEFAULT_LIMIT,
    MAX_LIMIT,
    InvalidOpportunityQuery,
    decode_cursor,
    encode_cursor,
)

CENT = Decimal("0.01")
CLOSED = "CLOSED_CONFIRMED"
LIST_STATUSES = ("open", "closed", "all")


class PositionNotFound(LookupError):
    pass


@dataclass(frozen=True)
class PositionQuery:
    status: str
    limit: int
    before_sequence: int | None


def _money(value) -> str | None:
    return None if value is None else str(Decimal(value).quantize(CENT, ROUND_DOWN))


def _number(value) -> str | None:
    return None if value is None else str(Decimal(value).normalize())


def _at(value) -> str | None:
    return None if value is None else iso_utc(value)


def parse_positions_query(items: list[tuple[str, str]]) -> PositionQuery:
    values: dict[str, str] = {}
    for name, value in items:
        if name not in ("status", "limit", "cursor"):
            continue
        if name in values:
            raise InvalidOpportunityQuery(name)
        values[name] = value
    values = {k: v for k, v in values.items() if v != ""}
    status = values.get("status", "open")
    if status not in LIST_STATUSES:
        raise InvalidOpportunityQuery("status")
    limit = DEFAULT_LIMIT
    if "limit" in values:
        raw = values["limit"]
        if not (raw.isascii() and raw.isdigit() and len(raw) <= 3):
            raise InvalidOpportunityQuery("limit")
        limit = int(raw)
        if not 1 <= limit <= MAX_LIMIT:
            raise InvalidOpportunityQuery("limit")
    cursor = decode_cursor(values["cursor"]) if "cursor" in values else None
    return PositionQuery(status, limit, cursor)


_CLOSED = f"""EXISTS (
    SELECT 1 FROM shadow_position_events e
    WHERE e.position_id = p.position_id AND e.status = '{CLOSED}')"""


def list_positions(connection, owner_id: str, query: PositionQuery) -> dict:
    condition = {"open": f"NOT {_CLOSED}", "closed": _CLOSED, "all": "true"}[
        query.status
    ]
    rows = connection.execute(
        text(f"""
            SELECT p.position_id, p.sequence FROM shadow_positions p
            WHERE p.owner_id = :owner AND {condition}
              AND (CAST(:before AS bigint) IS NULL OR p.sequence < :before)
            ORDER BY p.sequence DESC
            LIMIT :limit
        """),
        {"owner": owner_id, "before": query.before_sequence, "limit": query.limit + 1},
    ).all()
    page = rows[: query.limit]
    return {
        "items": [position_data(connection, owner_id, r.position_id) for r in page],
        "next_cursor": encode_cursor(page[-1].sequence)
        if len(rows) > query.limit
        else None,
    }


def position_data(connection, owner_id: str, position_id: UUID) -> dict[str, Any]:
    position = connection.execute(
        text("""
            SELECT p.*,
                   (SELECT e.status FROM shadow_position_events e
                    WHERE e.position_id = p.position_id
                    ORDER BY e.sequence DESC LIMIT 1) AS status,
                   (SELECT e.created_at FROM shadow_position_events e
                    WHERE e.position_id = p.position_id
                      AND e.status = 'CLOSED_CONFIRMED') AS closed_at
            FROM shadow_positions p
            WHERE p.position_id = :id AND p.owner_id = :owner
        """),
        {"id": position_id, "owner": owner_id},
    ).one_or_none()
    if position is None:
        raise PositionNotFound(position_id)
    mappings = connection.execute(
        text("""
            SELECT m.mapping_id, m.source_wallet, m.sizing_source,
                   m.copy_relationship, c.display_label,
                   e.mapping_status, e.attribution_size, e.attribution_notional,
                   e.entry_price, e.deferred_notional,
                   (SELECT max(x.source_event_at) FROM shadow_mapping_events x
                    WHERE x.mapping_id = m.mapping_id) AS last_mirrored_event_at
            FROM shadow_position_mappings m
            LEFT JOIN trader_candidates c ON c.id = m.trader_candidate_id
            JOIN LATERAL (
                SELECT * FROM shadow_mapping_events e
                WHERE e.mapping_id = m.mapping_id
                ORDER BY e.sequence DESC LIMIT 1
            ) e ON true
            WHERE m.position_id = :id
            ORDER BY m.sequence
        """),
        {"id": position_id},
    ).all()
    fills = connection.execute(
        text("""
            SELECT f.*, m.source_wallet FROM shadow_fills f
            JOIN shadow_position_mappings m ON m.mapping_id = f.mapping_id
            WHERE f.position_id = :id ORDER BY f.sequence
        """),
        {"id": position_id},
    ).all()
    check = connection.execute(
        text("""
            SELECT result, mismatch_codes, created_at FROM shadow_reconciliations
            WHERE position_id = :id ORDER BY sequence DESC LIMIT 1
        """),
        {"id": position_id},
    ).one_or_none()
    gross = sum((m.attribution_notional for m in mappings), Decimal(0))
    size = sum((m.attribution_size for m in mappings), Decimal(0))
    return {
        "position_id": str(position.position_id),
        "asset": position.asset,
        "direction": position.direction,
        "status": position.status,
        "opened_at": _at(position.opened_at),
        "closed_at": _at(position.closed_at),
        "gross_notional": _money(gross),
        # Notional-weighted entry of what is still held, at the reference price.
        "simulated_entry_price": _number(gross / size) if size > 0 else None,
        "sizing_source": mappings[0].sizing_source if mappings else None,
        "mappings": [
            {
                "trader": {"wallet": m.source_wallet, "display_name": m.display_label},
                "mapping_status": m.mapping_status,
                "attribution_size": _number(m.attribution_size),
                "attribution_notional": _money(m.attribution_notional),
                "deferred_reduction_notional": _money(m.deferred_notional),
                "sizing_source": m.sizing_source,
                "last_mirrored_event_at": _at(m.last_mirrored_event_at),
            }
            for m in mappings
        ],
        "fills": [
            {
                "fill_id": str(f.fill_id),
                "label": f.label,
                "trader_wallet": f.source_wallet,
                "action": f.action,
                "side": f.side,
                "size": _number(f.size),
                "notional": _money(f.notional),
                "price_status": f.price_status,
                "reference_price": _number(f.reference_price),
                "simulated_price": _number(f.simulated_price),
                "fee": _number(f.fee_usd),
                "slippage": _number(f.slippage_usd),
                "slippage_bps": _number(f.slippage_bps),
                "realized_pnl_gross": _number(f.realized_pnl_gross),
                "simulated_execution_at": _at(f.simulated_execution_at),
                "fill_model_version": f.fill_model_version,
            }
            for f in fills
        ],
        "exit_below_minimum_unverified": any(
            f.detail.get("exit_flag") == EXIT_BELOW_MINIMUM_UNVERIFIED for f in fills
        ),
        "reconciliation": None
        if check is None
        else {
            "result": check.result,
            "mismatch_codes": list(check.mismatch_codes),
            "checked_at": _at(check.created_at),
        },
        "live_eligible": False,
        "live_ineligible_reasons": [LIVE_NOT_AUTHORIZED_DAY2],
    }
