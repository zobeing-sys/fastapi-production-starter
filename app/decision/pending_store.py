"""Pending Entry storage (Prompt 3 Sections 31-40, migration 0027).

SHADOW ONLY. Both tables are append-only. An entry with no event is
PENDING_ENTRY; it gains at most one USER_OVERRIDE_RECEIVED event and at most
one terminal event, enforced by unique indexes. A terminal entry never comes
back (Section 40): a later opportunity on the same trader and asset is a new
source event, a new decision and a new entry.

Every reader and writer of one entry takes ``lock_entry`` first, because the
runtime role has no UPDATE right and so cannot use ``SELECT ... FOR UPDATE``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import text

from app.decision.capital import CapitalSnapshot
from app.decision.evidence import Part
from app.services.audit_journal import record_audit

TIMER = timedelta(seconds=60)  # also a CHECK constraint in migration 0027
SHADOW_PENDING_ENTRY_CREATED = "SHADOW_PENDING_ENTRY_CREATED"

PENDING_ENTRY = "PENDING_ENTRY"
USER_OVERRIDE_RECEIVED = "USER_OVERRIDE_RECEIVED"
REVALIDATING = "REVALIDATING"
AUTO_FALLBACK_READY = "AUTO_FALLBACK_READY"
EXECUTED_SHADOW = "EXECUTED_SHADOW"
CANCELED_SIGNAL_UNRELIABLE = "CANCELED_SIGNAL_UNRELIABLE"
CANCELED_ASSET_RISK_CHANGED = "CANCELED_ASSET_RISK_CHANGED"
CANCELED_ASSET_NOT_AUTHORIZED = "CANCELED_ASSET_NOT_AUTHORIZED"
CANCELED_SOURCE_CLOSED = "CANCELED_SOURCE_CLOSED"
CANCELED_SOURCE_CHANGED = "CANCELED_SOURCE_CHANGED"
CANCELED_TOO_LATE = "CANCELED_TOO_LATE"
CANCELED_RISK = "CANCELED_RISK"
CANCELED_UNIT_TOO_SMALL = "CANCELED_UNIT_TOO_SMALL"
EXPIRED = "EXPIRED"

# Section 39. REVALIDATING and AUTO_FALLBACK_READY are never stored: the
# revalidation and the simulated fill commit in one transaction. REVALIDATING
# is reported while a due entry waits for it.
ACTIVE_STATUSES = (PENDING_ENTRY, USER_OVERRIDE_RECEIVED, REVALIDATING)
CANCELED_STATUSES = (
    CANCELED_SIGNAL_UNRELIABLE,
    CANCELED_ASSET_RISK_CHANGED,
    CANCELED_ASSET_NOT_AUTHORIZED,
    CANCELED_SOURCE_CLOSED,
    CANCELED_SOURCE_CHANGED,
    CANCELED_TOO_LATE,
    CANCELED_RISK,
    CANCELED_UNIT_TOO_SMALL,
)
TERMINAL_STATUSES = (EXECUTED_SHADOW, *CANCELED_STATUSES, EXPIRED)
ALL_STATUSES = (
    PENDING_ENTRY,
    USER_OVERRIDE_RECEIVED,
    REVALIDATING,
    AUTO_FALLBACK_READY,
    *TERMINAL_STATUSES,
)


@dataclass(frozen=True)
class EntryRow:
    pending_entry_id: UUID
    sequence: int
    owner_id: str
    execution_intent_id: UUID
    source_event_id: UUID
    trader_candidate_id: UUID
    source_wallet: str
    asset: str
    direction: str
    timer_started_at: datetime
    timer_expires_at: datetime
    base_unit: Decimal
    fallback_maximum: Decimal
    reserved_notional: Decimal
    asset_authorization_state: str | None
    asset_risk_state: str
    asset_risk_evaluated_at: datetime
    signal_status: str
    entry_quality: str | None
    risk_result: str
    decision_event_age_seconds: Decimal | None
    created_at: datetime


@dataclass(frozen=True)
class Override:
    event_id: UUID
    client_request_id: UUID
    sizing_choice: str
    preset_id: str | None
    requested_amount: Decimal | None
    execute_now: bool
    created_at: datetime


@dataclass(frozen=True)
class Terminal:
    event_id: UUID
    status: str
    result_intent_id: UUID | None
    detail: dict[str, Any]
    created_at: datetime


@dataclass(frozen=True)
class EntryState:
    entry: EntryRow
    override: Override | None
    terminal: Terminal | None

    def stored_status(self) -> str:
        if self.terminal is not None:
            return self.terminal.status
        return USER_OVERRIDE_RECEIVED if self.override else PENDING_ENTRY

    def due(self, now: datetime) -> bool:
        """Revalidation is due: the timer ran out, or the owner said now."""
        if self.terminal is not None:
            return False
        if self.override is not None and self.override.execute_now:
            return True
        return now >= self.entry.timer_expires_at

    def status(self, now: datetime) -> str:
        """The contract status: a due entry is reported as REVALIDATING."""
        return REVALIDATING if self.due(now) else self.stored_status()


def lock_entry(connection, pending_entry_id: UUID) -> None:
    connection.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"fomocopy_shadow_pending_entry_v1:{pending_entry_id}"},
    )


def create_pending_entry(
    connection,
    *,
    owner_id: str,
    execution_intent_id: UUID,
    part: Part,
    direction: str,
    now: datetime,
    capital: CapitalSnapshot,
    reserved_notional: Decimal,
    asset_authorization_state: str | None,
    asset_risk_state: str,
    signal_status: str,
    entry_quality: str | None,
    risk_result: str,
    event_age_seconds: Decimal | None,
) -> UUID:
    """Same transaction as the accepted decision; the timer starts at ``now``,
    the database time of that decision (Section 32)."""
    event = part.event
    entry_id = connection.execute(
        text("""
            INSERT INTO shadow_pending_entries
                (owner_id, execution_intent_id, source_event_id,
                 trader_candidate_id, source_wallet, asset, direction,
                 timer_started_at, timer_expires_at, base_unit, fallback_maximum,
                 reserved_notional, asset_authorization_state, asset_risk_state,
                 asset_risk_evaluated_at, signal_status, entry_quality,
                 risk_result, decision_event_age_seconds)
            VALUES (:owner, :intent, :event, :candidate, :wallet, :asset,
                    :direction, :now, CAST(:now AS timestamptz) + :timer,
                    :base_unit, :fallback, :reserved, :authorization, :risk_state,
                    :now, :signal, :entry_quality, :risk_result, :age)
            RETURNING pending_entry_id
        """),
        {
            "owner": owner_id,
            "intent": execution_intent_id,
            "event": event.id,
            "candidate": event.candidate_id,
            "wallet": event.wallet,
            "asset": event.asset,
            "direction": direction,
            "now": now,
            "timer": TIMER,
            "base_unit": capital.base_unit,
            "fallback": capital.fallback_maximum,
            "reserved": reserved_notional,
            "authorization": asset_authorization_state,
            "risk_state": asset_risk_state,
            "signal": signal_status,
            "entry_quality": entry_quality,
            "risk_result": risk_result,
            "age": event_age_seconds,
        },
    ).scalar_one()
    record_audit(  # Section 63: the timer lifecycle starts here
        connection,
        action=SHADOW_PENDING_ENTRY_CREATED,
        target=f"pending_entry:{entry_id}",
        after={
            "pending_entry_id": str(entry_id),
            "execution_intent_id": str(execution_intent_id),
            "source_event_id": str(event.id),
            "asset": event.asset,
            "direction": direction,
            "timer_started_at": now,
            "timer_seconds": int(TIMER.total_seconds()),
            "base_unit": str(capital.base_unit),
            "fallback_maximum": str(capital.fallback_maximum),
            "execution_mode": "SHADOW",
        },
    )
    return entry_id


_ENTRY_COLUMNS = ", ".join(EntryRow.__dataclass_fields__)


def load_entry_state(
    connection, pending_entry_id: UUID, owner_id: str | None = None
) -> EntryState | None:
    """The entry and its events; None when absent or owned by someone else."""
    row = connection.execute(
        text(f"""
            SELECT {_ENTRY_COLUMNS} FROM shadow_pending_entries
            WHERE pending_entry_id = :id
              AND (CAST(:owner AS text) IS NULL OR owner_id = :owner)
        """),
        {"id": pending_entry_id, "owner": owner_id},
    ).mappings().one_or_none()
    if row is None:
        return None
    override = terminal = None
    for event in connection.execute(
        text("""
            SELECT id, status, client_request_id, sizing_choice, preset_id,
                   requested_amount, execute_now, result_intent_id, detail,
                   created_at
            FROM shadow_pending_entry_events
            WHERE pending_entry_id = :id
            ORDER BY sequence
        """),
        {"id": pending_entry_id},
    ):
        if event.status == USER_OVERRIDE_RECEIVED:
            override = Override(
                event.id,
                event.client_request_id,
                event.sizing_choice,
                event.preset_id,
                event.requested_amount,
                event.execute_now,
                event.created_at,
            )
        else:
            terminal = Terminal(
                event.id,
                event.status,
                event.result_intent_id,
                event.detail,
                event.created_at,
            )
    return EntryState(EntryRow(**row), override, terminal)


def active_entry_ids(connection, owner_id: str) -> list[UUID]:
    return list(
        connection.execute(
            text("""
                SELECT p.pending_entry_id FROM shadow_pending_entries p
                WHERE p.owner_id = :owner
                  AND NOT EXISTS (
                      SELECT 1 FROM shadow_pending_entry_events t
                      WHERE t.pending_entry_id = p.pending_entry_id
                        AND t.status <> 'USER_OVERRIDE_RECEIVED'
                  )
                ORDER BY p.sequence
            """),
            {"owner": owner_id},
        ).scalars()
    )


def record_terminal(
    connection,
    state: EntryState,
    status: str,
    *,
    detail: dict[str, Any],
    result_intent_id: UUID | None = None,
) -> UUID:
    if status not in TERMINAL_STATUSES:
        raise ValueError(f"Not a terminal pending entry status: {status}")
    return connection.execute(
        text("""
            INSERT INTO shadow_pending_entry_events
                (pending_entry_id, owner_id, status, result_intent_id, detail)
            VALUES (:entry, :owner, :status, :result, CAST(:detail AS jsonb))
            RETURNING id
        """),
        {
            "entry": state.entry.pending_entry_id,
            "owner": state.entry.owner_id,
            "status": status,
            "result": result_intent_id,
            "detail": _json(detail),
        },
    ).scalar_one()


def record_override(
    connection,
    state: EntryState,
    *,
    client_request_id: UUID,
    sizing_choice: str,
    preset_id: str | None,
    requested_amount: Decimal,
    execute_now: bool,
) -> UUID:
    return connection.execute(
        text("""
            INSERT INTO shadow_pending_entry_events
                (pending_entry_id, owner_id, status, client_request_id,
                 sizing_choice, preset_id, requested_amount, execute_now)
            VALUES (:entry, :owner, 'USER_OVERRIDE_RECEIVED', :request, :choice,
                    :preset, :amount, :now)
            RETURNING id
        """),
        {
            "entry": state.entry.pending_entry_id,
            "owner": state.entry.owner_id,
            "request": client_request_id,
            "choice": sizing_choice,
            "preset": preset_id,
            "amount": requested_amount,
            "now": execute_now,
        },
    ).scalar_one()


def _json(value: dict[str, Any]) -> str:
    return json.dumps(value, default=str)
