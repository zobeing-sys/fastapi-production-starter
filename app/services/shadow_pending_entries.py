"""Pending Entries for the Shadow API (contract 3.4, 3.5 and 3.6).

The backend decides; Base44 displays. A user override is only RECORDED here:
it is applied later by the T+60 revalidation (``app.decision.pending``), which
runs every safety check again and may reduce or cancel it (Prompt 3 S33).

SHADOW ONLY. NO TRADING. NO ORDERS. NO FUNDS MOVEMENT.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_DOWN, Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import text

from app.core.reference_clock import db_now
from app.core.shadow_api import iso_utc
from app.decision import pending_store as S
from app.decision.capital_store import current_capital_configuration
from app.decision.order_sizing import HYPERLIQUID_PERP, min_notional_for
from app.decision.reasons import LIVE_INELIGIBLE_ASSET
from app.services.audit_journal import record_audit
from app.services.shadow_opportunities import (
    DEFAULT_LIMIT,
    MAX_LIMIT,
    InvalidOpportunityQuery,
    decode_cursor,
    encode_cursor,
)

USER_OVERRIDE_RECEIVED_AUDIT = "USER_OVERRIDE_RECEIVED"
CENT = Decimal("0.01")
CAUTION = "RISK_CAUTION"
DISPLAY_STATUS = {
    S.PENDING_ENTRY: "SHADOW · NEW OPPORTUNITY",
    S.USER_OVERRIDE_RECEIVED: "SHADOW · YOUR AMOUNT RECEIVED",
    S.REVALIDATING: "SHADOW · REVALIDATING",
    S.AUTO_FALLBACK_READY: "SHADOW · EXECUTING SIMULATION",
    S.EXECUTED_SHADOW: "SHADOW · SIMULATED ENTRY OPENED",
    S.CANCELED_SIGNAL_UNRELIABLE: "ENTRY CANCELED · SIGNAL UNRELIABLE",
    S.CANCELED_ASSET_RISK_CHANGED: "ENTRY CANCELED · ASSET RISK CHANGED",
    S.CANCELED_ASSET_NOT_AUTHORIZED: "ENTRY CANCELED · ASSET NOT AUTHORIZED",
    S.CANCELED_SOURCE_CLOSED: "ENTRY CANCELED · SOURCE CLOSED",
    S.CANCELED_SOURCE_CHANGED: "ENTRY CANCELED · SOURCE CHANGED",
    S.CANCELED_TOO_LATE: "ENTRY CANCELED · TOO LATE",
    S.CANCELED_RISK: "ENTRY CANCELED · RISK LIMIT",
    S.CANCELED_UNIT_TOO_SMALL: "ENTRY CANCELED · BELOW EXCHANGE MINIMUM",
    S.EXPIRED: "ENTRY EXPIRED",
}
CAUTION_NEW_OPPORTUNITY = "SHADOW · ASSET RISK CAUTION · NEW OPPORTUNITY"
COUNTDOWN_STATUSES = (S.PENDING_ENTRY, S.USER_OVERRIDE_RECEIVED)
LIST_STATUSES = ("active", "terminal", "all")


class PendingEntryNotFound(Exception):
    """Absent, or owned by someone else (answered 404, never 403)."""


class OverrideRefused(Exception):
    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(code)
        self.status_code, self.code, self.message = status_code, code, message


@dataclass(frozen=True)
class OverrideRequest:
    client_request_id: UUID
    sizing_choice: str
    preset_id: str | None
    amount: Decimal | None
    execute_now: bool


@dataclass(frozen=True)
class ListQuery:
    status: str = "active"
    limit: int = DEFAULT_LIMIT
    before_sequence: int | None = None


def _money(value) -> str:
    return str(Decimal(value).quantize(CENT, rounding=ROUND_DOWN))


# --------------------------------------------------------------------------
# 3.6 Override
# --------------------------------------------------------------------------


def record_user_override(
    connection, *, owner_id: str, pending_entry_id: UUID, request: OverrideRequest
) -> dict[str, Any]:
    """Validate and record one override. The caller commits (idempotency row
    and override in one transaction)."""
    S.lock_entry(connection, pending_entry_id)
    state = S.load_entry_state(connection, pending_entry_id, owner_id)
    if state is None:
        raise PendingEntryNotFound
    if state.terminal is not None:
        raise OverrideRefused(409, "ENTRY_NOT_PENDING", "The entry is not pending.")
    if state.override is not None:
        raise OverrideRefused(
            409,
            "OVERRIDE_ALREADY_RECEIVED",
            "An amount was already received for this entry.",
        )
    if db_now(connection) >= state.entry.timer_expires_at:
        raise OverrideRefused(409, "TIMER_EXPIRED", "The 60-second timer expired.")
    configuration = current_capital_configuration(connection, owner_id)
    if configuration is None:
        raise OverrideRefused(409, "ENTRY_NOT_PENDING", "The entry is not pending.")
    capital = configuration[1]
    amount = _requested_amount(request, capital, state.entry)
    event_id = S.record_override(
        connection,
        state,
        client_request_id=request.client_request_id,
        sizing_choice=request.sizing_choice,
        preset_id=request.preset_id,
        requested_amount=amount,
        execute_now=request.execute_now,
    )
    record_audit(
        connection,
        action=USER_OVERRIDE_RECEIVED_AUDIT,
        target=f"pending_entry:{pending_entry_id}",
        actor_type="user",
        actor_id=owner_id,
        after={
            "pending_entry_id": str(pending_entry_id),
            "event_id": str(event_id),
            "sizing_choice": request.sizing_choice,
            "preset_id": request.preset_id,
            "requested_amount": _money(amount),
            "execute_now": request.execute_now,
            "client_request_id": str(request.client_request_id),
            "execution_mode": "SHADOW",
        },
    )
    return {
        "status": S.USER_OVERRIDE_RECEIVED,
        "accepted_amount_requested": _money(amount),
        "final_amount": None,
    }


def _requested_amount(request: OverrideRequest, capital, entry) -> Decimal:
    caution = entry.asset_risk_state == CAUTION
    if request.sizing_choice == "BASE_UNIT" or request.preset_id == "BASE_UNIT":
        return capital.base_unit
    if request.preset_id == "FALLBACK_MAX":
        if caution:
            raise _preset_not_available()
        return capital.fallback_maximum
    amount = request.amount
    minimum, _ = min_notional_for(HYPERLIQUID_PERP, entry.asset)
    if amount < minimum:
        raise OverrideRefused(
            422,
            "AMOUNT_BELOW_EXCHANGE_MINIMUM",
            f"amount must be at least {_money(minimum)}.",
        )
    if amount > capital.authorized_trading_capital:
        raise OverrideRefused(
            422,
            "AMOUNT_ABOVE_AUTHORIZED_CAPITAL",
            "amount is above the authorized trading capital.",
        )
    if caution and amount > capital.base_unit:
        raise _preset_not_available()
    return amount


def _preset_not_available() -> OverrideRefused:
    return OverrideRefused(
        422,
        "PRESET_NOT_AVAILABLE",
        "Only the Base Unit is available for an ASSET RISK CAUTION entry.",
    )


# --------------------------------------------------------------------------
# 3.4 / 3.5 Read
# --------------------------------------------------------------------------


def parse_list_query(items: list[tuple[str, str]]) -> ListQuery:
    values: dict[str, str] = {}
    for name, value in items:
        if name not in ("status", "limit", "cursor"):
            continue
        if name in values:
            raise InvalidOpportunityQuery(name)
        values[name] = value
    values = {k: v for k, v in values.items() if v != ""}
    status = values.get("status", "active")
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
    return ListQuery(status, limit, cursor)


def list_pending_entries(connection, owner_id: str, query: ListQuery) -> dict:
    terminal = """EXISTS (
        SELECT 1 FROM shadow_pending_entry_events t
        WHERE t.pending_entry_id = p.pending_entry_id
          AND t.status <> 'USER_OVERRIDE_RECEIVED')"""
    condition = {
        "active": f"NOT {terminal}",
        "terminal": terminal,
        "all": "true",
    }[query.status]
    rows = connection.execute(
        text(f"""
            SELECT p.pending_entry_id, p.sequence FROM shadow_pending_entries p
            WHERE p.owner_id = :owner AND {condition}
              AND (CAST(:before AS bigint) IS NULL OR p.sequence < :before)
            ORDER BY p.sequence DESC
            LIMIT :limit
        """),
        {"owner": owner_id, "before": query.before_sequence, "limit": query.limit + 1},
    ).all()
    page = rows[: query.limit]
    now = db_now(connection)
    items = [
        pending_entry_data(connection, owner_id, row.pending_entry_id, now=now)
        for row in page
    ]
    more = len(rows) > query.limit
    return {
        "items": items,
        "next_cursor": encode_cursor(page[-1].sequence) if more else None,
    }


def pending_entry_data(
    connection, owner_id: str, pending_entry_id: UUID, *, now: datetime | None = None
) -> dict[str, Any]:
    state = S.load_entry_state(connection, pending_entry_id, owner_id)
    if state is None:
        raise PendingEntryNotFound
    now = now or db_now(connection)
    entry = state.entry
    intent = connection.execute(
        text("""
            SELECT i.trader_score, i.copyability, i.copy_quality, i.entry_quality,
                   i.opportunity_score, i.risk_result, i.risk_reasons,
                   i.asset_risk_coverage, i.live_ineligible_reasons,
                   c.display_label
            FROM execution_intents i
            JOIN trader_candidates c ON c.id = :candidate
            WHERE i.execution_intent_id = :id
        """),
        {"id": entry.execution_intent_id, "candidate": entry.trader_candidate_id},
    ).one()
    status = state.status(now)
    caution = entry.asset_risk_state == CAUTION
    presets = [{"preset_id": "BASE_UNIT", "amount": _money(entry.base_unit)}]
    if not caution:
        presets.append(
            {"preset_id": "FALLBACK_MAX", "amount": _money(entry.fallback_maximum)}
        )
    display = DISPLAY_STATUS[status]
    if status == S.PENDING_ENTRY and caution:
        display = CAUTION_NEW_OPPORTUNITY
    return {
        "pending_entry_id": str(entry.pending_entry_id),
        "execution_intent_id": str(entry.execution_intent_id),
        "status": status,
        "display_status": display,
        "countdown": {
            "timer_started_at": iso_utc(entry.timer_started_at),
            "timer_expires_at": iso_utc(entry.timer_expires_at),
        }
        if status in COUNTDOWN_STATUSES
        else None,
        "trader": {"wallet": entry.source_wallet, "display_name": intent.display_label},
        "asset": entry.asset,
        "direction": entry.direction,
        "asset_authorization": {
            "state": entry.asset_authorization_state,
            "live_eligible_asset": LIVE_INELIGIBLE_ASSET
            not in intent.live_ineligible_reasons,
        },
        "asset_risk": {
            "state": entry.asset_risk_state,
            "coverage": intent.asset_risk_coverage,
            "evaluated_at": iso_utc(entry.asset_risk_evaluated_at),
        },
        "trader_score": _score(intent.trader_score, value=True),
        "copyability": _score(intent.copyability, value=False),
        "copy_quality": intent.copy_quality,
        "entry_quality": entry.entry_quality,
        "opportunity_rank": (intent.opportunity_score or {}).get("rank"),
        "risk_result": {
            "result": intent.risk_result,
            "reasons": list(intent.risk_reasons),
        },
        "base_unit": _money(entry.base_unit),
        "auto_fallback_maximum": _money(entry.fallback_maximum),
        "allowed_presets": presets,
        "user_override": None
        if state.override is None
        else {
            "sizing_choice": state.override.sizing_choice,
            "preset_id": state.override.preset_id,
            "amount_requested": _money(state.override.requested_amount),
            "execute_now": state.override.execute_now,
            "received_at": iso_utc(state.override.created_at),
        },
        **_result(connection, state),
        "live_eligible": False,
        "live_ineligible_reasons": list(intent.live_ineligible_reasons),
    }


def _score(record: dict | None, *, value: bool) -> dict[str, Any] | None:
    """Below ESTABLISHED a score has a band only (P3 S16, no false precision)."""
    if record is None:
        return None
    data: dict[str, Any] = {"state": record["state"], "band": record["band"]}
    if value:
        data["value"] = (
            record["value"] if record["state"] == "ESTABLISHED" else None
        )
    else:
        data["pending_data"] = list(record.get("missing") or [])
    return data


def _result(connection, state: S.EntryState) -> dict[str, Any]:
    """The revalidation outcome: sizing source, final amount, cancel reason."""
    terminal = state.terminal
    empty = {
        "sizing_source": None,
        "final_amount": None,
        "result_execution_intent_id": None,
        "cancel_reason": None,
    }
    if terminal is None:
        return empty
    detail = terminal.detail or {}
    data = {
        **empty,
        "sizing_source": detail.get("sizing_source"),
        "result_execution_intent_id": None
        if terminal.result_intent_id is None
        else str(terminal.result_intent_id),
    }
    if terminal.status == S.EXECUTED_SHADOW:
        final = detail.get("final_notional")
        data["final_amount"] = None if final is None else _money(final)
    else:
        reasons = detail.get("reasons") or []
        data["cancel_reason"] = detail.get("reject_reason_code") or (
            reasons[0] if reasons else terminal.status
        )
    return data
