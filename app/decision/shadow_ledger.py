"""Shadow executor and Attribution Ledger (Prompt 3 Sections 41-52).

SHADOW ONLY. NO TRADING. NO ORDERS. This module writes simulated fills and
ledger rows to the database and nothing else: it holds no exchange key, no
Agent Wallet key and no order endpoint (Section 29), and imports no network
client (enforced by ``tests/test_day2_shadow_executor.py``).

``record_mutation`` runs inside the transaction that stores the decision, so a
decision, its fill, its ledger row and its reconciliation commit together: a
worker restart can neither lose nor repeat a fill (one fill per decision,
unique index).

Model:

- A Shadow position is account-style: one per owner, asset and direction,
  from its first mapped OPEN until it is confirmed closed (Section 48).
- Each source trader has a mapping to it with its own attribution, so two
  traders on the same asset and direction stay independent (Sections 48-49).
- After every mutation the ledger is reconciled against the decision's
  projected attribution and the position's fills (Section 51). A mismatch is
  recorded and audited, never repaired silently.
- A FULL_CLOSE is CLOSED_CONFIRMED only once reconciliation verifies zero
  mapped exposure (Section 45); otherwise the position is
  EXIT_FAILED_CRITICAL.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import text

from app.decision import alerts as A
from app.decision.evidence import Attribution, MarketSnapshot, Part
from app.decision.shadow_fill import ENTRY_ACTIONS, FillPolicy, simulate
from app.services.audit_journal import record_audit

LOG = logging.getLogger("fomocopy.shadow_ledger")

ZERO = Decimal(0)
SIZE_TOLERANCE = Decimal("1e-12")
ACTIVE, DEFERRED, CLOSED = "ACTIVE", "REDUCE_DEFERRED", "CLOSED"
ATTRIBUTION_MISMATCH = "ATTRIBUTION_MISMATCH"
SHADOW_POSITION_MISMATCH = "SHADOW_POSITION_MISMATCH"
LIFECYCLE_MISMATCH = "LIFECYCLE_MISMATCH"
COPY_RELATIONSHIP = "SHADOW_FOLLOW"
ADOPTED_RELATIONSHIP = "ADOPTED_PROJECTION"
RECONCILIATION_MISMATCH_AUDIT = "SHADOW_RECONCILIATION_MISMATCH"
# Section 63: one ledger-mutation audit per mirrored lifecycle change.
LEDGER_MUTATION_AUDIT = {
    "OPEN": "SHADOW_OPEN",
    "INCREASE": "SHADOW_INCREASE",
    "REDUCE": "SHADOW_REDUCE",
    "FULL_CLOSE": "SHADOW_FULL_CLOSE",
}
OPEN_STATES = ("OPEN", "REDUCE_PENDING")


class LedgerConflict(RuntimeError):
    """The ledger cannot place this mutation; the decision is not stored."""


@dataclass(frozen=True)
class Mutation:
    """One accepted lifecycle change, as the decision recorded it."""

    owner_id: str
    intent_id: UUID
    part: Part
    direction: str
    before: Attribution | None
    after: Attribution | None
    now: datetime
    sizing_source: str | None = None  # OPEN only
    realized_pnl: Decimal | None = None
    exit_flag: str | None = None
    reconciliation_required: bool = False


@dataclass(frozen=True)
class MappingState:
    mapping_id: UUID
    position_id: UUID
    direction: str
    status: str
    size: Decimal
    notional: Decimal
    entry_price: Decimal | None
    deferred: Decimal


@dataclass(frozen=True)
class LedgerResult:
    position_id: UUID
    mapping_id: UUID
    fill_id: UUID | None
    position_status: str
    mismatches: tuple[str, ...]


# --------------------------------------------------------------------------
# Reads
# --------------------------------------------------------------------------


def current_mapping(connection, owner_id: str, wallet: str, asset: str):
    row = connection.execute(
        text("""
            SELECT m.mapping_id, m.position_id, m.source_direction AS direction,
                   e.mapping_status AS status, e.attribution_size AS size,
                   e.attribution_notional AS notional, e.entry_price,
                   e.deferred_notional AS deferred
            FROM shadow_position_mappings m
            JOIN LATERAL (
                SELECT * FROM shadow_mapping_events e
                WHERE e.mapping_id = m.mapping_id
                ORDER BY e.sequence DESC LIMIT 1
            ) e ON true
            WHERE m.owner_id = :owner AND m.source_wallet = :wallet
              AND m.source_asset = :asset AND e.mapping_status <> 'CLOSED'
            ORDER BY m.sequence DESC LIMIT 1
        """),
        {"owner": owner_id, "wallet": wallet, "asset": asset},
    ).mappings().one_or_none()
    return None if row is None else MappingState(**row)


def open_position(connection, owner_id: str, asset: str):
    return connection.execute(
        text("""
            SELECT p.position_id, p.direction FROM shadow_positions p
            WHERE p.owner_id = :owner AND p.asset = :asset
              AND NOT EXISTS (
                  SELECT 1 FROM shadow_position_events e
                  WHERE e.position_id = p.position_id
                    AND e.status IN ('CLOSED_CONFIRMED', 'EXIT_FAILED_CRITICAL')
              )
            ORDER BY p.sequence DESC LIMIT 1
        """),
        {"owner": owner_id, "asset": asset},
    ).one_or_none()


def position_status(connection, position_id: UUID) -> str | None:
    return connection.execute(
        text(
            "SELECT status FROM shadow_position_events WHERE position_id = :p "
            "ORDER BY sequence DESC LIMIT 1"
        ),
        {"p": position_id},
    ).scalar_one_or_none()


def _position_totals(
    connection, position_id: UUID
) -> tuple[Decimal, Decimal, int, bool]:
    """Mapped size, filled size, active mappings, any deferred reduction."""
    mapped, active, deferred = connection.execute(
        text("""
            SELECT COALESCE(sum(e.attribution_size), 0),
                   count(*) FILTER (WHERE e.mapping_status <> 'CLOSED'),
                   COALESCE(bool_or(e.mapping_status = 'REDUCE_DEFERRED'), false)
            FROM shadow_position_mappings m
            JOIN LATERAL (
                SELECT * FROM shadow_mapping_events e
                WHERE e.mapping_id = m.mapping_id
                ORDER BY e.sequence DESC LIMIT 1
            ) e ON true
            WHERE m.position_id = :p
        """),
        {"p": position_id},
    ).one()
    filled = connection.execute(
        text("""
            SELECT COALESCE(sum(CASE WHEN action IN ('OPEN','INCREASE')
                                     THEN size ELSE -size END), 0)
            FROM shadow_fills WHERE position_id = :p
        """),
        {"p": position_id},
    ).scalar_one()
    return mapped, filled, active, deferred


# --------------------------------------------------------------------------
# Writes
# --------------------------------------------------------------------------


def _insert(connection, sql: str, values: dict[str, Any]):
    return connection.execute(text(sql), values).scalar_one()


def _position_event(connection, m: Mutation, position_id: UUID, status: str,
                    detail: dict | None = None) -> None:
    connection.execute(
        text("""
            INSERT INTO shadow_position_events
                (position_id, owner_id, status, execution_intent_id, detail)
            VALUES (:p, :owner, :status, :intent, CAST(:detail AS jsonb))
        """),
        {"p": position_id, "owner": m.owner_id, "status": status,
         "intent": m.intent_id, "detail": json.dumps(detail or {})},
    )


def _create_position(connection, m: Mutation) -> UUID:
    position_id = _insert(connection, """
        INSERT INTO shadow_positions
            (owner_id, asset, direction, opened_by_intent_id, opened_at)
        VALUES (:owner, :asset, :direction, :intent, :now)
        RETURNING position_id
    """, {"owner": m.owner_id, "asset": m.part.event.asset,
          "direction": m.direction, "intent": m.intent_id, "now": m.now})
    _position_event(connection, m, position_id, "OPEN")
    return position_id


def _create_mapping(connection, m: Mutation, position_id: UUID, *,
                    relationship: str, sizing_source: str) -> UUID:
    event = m.part.event
    return _insert(connection, """
        INSERT INTO shadow_position_mappings
            (position_id, owner_id, trader_candidate_id, source_wallet,
             source_asset, source_direction, source_event_id, copy_relationship,
             opened_by_intent_id, sizing_source)
        VALUES (:p, :owner, :candidate, :wallet, :asset, :direction, :event,
                :relationship, :intent, :sizing)
        RETURNING mapping_id
    """, {"p": position_id, "owner": m.owner_id, "candidate": event.candidate_id,
          "wallet": event.wallet, "asset": event.asset, "direction": m.direction,
          "event": event.id, "relationship": relationship, "intent": m.intent_id,
          "sizing": sizing_source})


def _place(connection, m: Mutation) -> tuple[MappingState | None, UUID, UUID]:
    """The mapping before the mutation, and where the mutation goes."""
    wallet, asset = m.part.chain
    mapping = current_mapping(connection, m.owner_id, wallet, asset)
    if mapping is not None:
        return mapping, mapping.position_id, mapping.mapping_id
    if m.before is not None:
        # A position projected before the ledger existed: adopt it, and let
        # reconciliation record that the ledger had nothing (no silent repair).
        LOG.warning("Adopting an unmapped Shadow position wallet=%s asset=%s",
                    wallet, asset)
    elif m.part.action != "OPEN":
        raise LedgerConflict(f"No mapping for {m.part.action}")
    position = open_position(connection, m.owner_id, asset)
    if position is not None and position.direction != m.direction:
        # The Risk Engine blocks opposite directions (Section 50).
        raise LedgerConflict("Opposite direction on an open Shadow position")
    position_id = (
        position.position_id if position is not None
        else _create_position(connection, m)
    )
    mapping_id = _create_mapping(
        connection, m, position_id,
        relationship=COPY_RELATIONSHIP if m.before is None else ADOPTED_RELATIONSHIP,
        sizing_source=m.sizing_source or "BASE_UNIT",
    )
    return None, position_id, mapping_id


def _fill(connection, m: Mutation, position_id: UUID, mapping_id: UUID,
          market: MarketSnapshot | None, policy: FillPolicy) -> UUID | None:
    before, after = m.before, m.after
    size_before = before.size if before else ZERO
    notional_before = before.notional if before else ZERO
    size_after = after.size if after else ZERO
    notional_after = after.notional if after else ZERO
    if m.part.action in ENTRY_ACTIONS:
        size, notional = size_after - size_before, notional_after - notional_before
    else:
        size, notional = size_before - size_after, notional_before - notional_after
    if notional <= 0:
        return None  # a deferred reduction (D1): nothing is filled yet
    event = m.part.event
    simulated = simulate(action=m.part.action, direction=m.direction,
                         notional=notional, size=size, asset=event.asset, market=market,
                         decided_at=m.now, policy=policy)
    latency = None
    if event.source_event_at is not None and event.source_event_at <= m.now:
        latency = Decimal(str((m.now - event.source_event_at).total_seconds()))
    detail = dict(simulated.detail)
    if m.exit_flag:
        detail["exit_flag"] = m.exit_flag
    return _insert(connection, """
        INSERT INTO shadow_fills
            (owner_id, position_id, mapping_id, execution_intent_id, action, side,
             size, notional, price_status, reference_price, simulated_price,
             slippage_bps, slippage_usd, fee_rate, fee_usd, realized_pnl_gross,
             market_observed_at, decision_latency_seconds, fill_model_version,
             simulated_execution_at, detail)
        VALUES (:owner, :p, :m, :intent, :action, :side, :size, :notional,
                :status, :reference, :simulated, :bps, :slip, :rate, :fee, :pnl,
                :observed, :latency, :version, :now, CAST(:detail AS jsonb))
        RETURNING fill_id
    """, {"owner": m.owner_id, "p": position_id, "m": mapping_id,
          "intent": m.intent_id, "action": m.part.action, "side": simulated.side,
          "size": size, "notional": notional, "status": simulated.price_status,
          "reference": simulated.reference_price,
          "simulated": simulated.simulated_price, "bps": simulated.slippage_bps,
          "slip": simulated.slippage_usd, "rate": simulated.fee_rate,
          "fee": simulated.fee_usd,
          "pnl": None if simulated.price_status == "UNKNOWN" else m.realized_pnl,
          "observed": simulated.market_observed_at, "latency": latency,
          "version": policy.version, "now": m.now, "detail": json.dumps(detail)})


def _mapping_event(connection, m: Mutation, mapping_id: UUID,
                   fill_id: UUID | None) -> None:
    after = m.after
    if after is None:
        status, size, notional, price, deferred = CLOSED, ZERO, ZERO, None, ZERO
    else:
        status = DEFERRED if after.deferred > 0 else ACTIVE
        size, notional = after.size, after.notional
        price, deferred = after.entry_price, after.deferred
    connection.execute(
        text("""
            INSERT INTO shadow_mapping_events
                (mapping_id, owner_id, execution_intent_id, source_event_id, fill_id,
                 mapping_status, attribution_size, attribution_notional,
                 entry_price, deferred_notional, source_event_at)
            VALUES (:m, :owner, :intent, :event, :fill, :status, :size, :notional,
                    :price, :deferred, :at)
        """),
        {"m": mapping_id, "owner": m.owner_id, "intent": m.intent_id,
         "event": m.part.event.id, "fill": fill_id, "status": status,
         "size": size, "notional": notional, "price": price,
         "deferred": deferred, "at": m.part.event.source_event_at},
    )


# --------------------------------------------------------------------------
# Reconciliation (Section 51)
# --------------------------------------------------------------------------


def _same(state: MappingState | None, expected: Attribution | None) -> bool:
    if state is None or expected is None:
        return state is None and expected is None
    return (
        state.direction == expected.direction
        and state.size == expected.size
        and state.notional == expected.notional
        and state.entry_price == expected.entry_price
        and state.deferred == expected.deferred
    )


def _lifecycle_ok(m: Mutation) -> bool:
    if m.reconciliation_required:
        return False  # the source change could not be mirrored exactly
    action, after = m.part.action, m.after
    if action == "FULL_CLOSE":
        return after is None
    if action in ENTRY_ACTIONS:
        return after is not None and after.direction == m.direction
    return after is None or after.direction == m.direction


def _reconcile(connection, m: Mutation, ledger_before: MappingState | None,
               position_id: UUID, mapping_id: UUID) -> tuple[str, ...]:
    mapped, filled, active, _ = _position_totals(connection, position_id)
    codes = []
    if not _same(ledger_before, m.before):
        codes.append(ATTRIBUTION_MISMATCH)
    if abs(mapped - filled) > SIZE_TOLERANCE:
        codes.append(SHADOW_POSITION_MISMATCH)
    if not _lifecycle_ok(m):
        codes.append(LIFECYCLE_MISMATCH)
    detail = {
        "action": m.part.action,
        "source_event_id": str(m.part.event.id),
        "ledger_before": None if ledger_before is None else {
            "size": str(ledger_before.size),
            "notional": str(ledger_before.notional),
            "deferred": str(ledger_before.deferred),
        },
        "expected_before": m.before.record() if m.before else None,
        "expected_after": m.after.record() if m.after else None,
        "position_mapped_size": str(mapped),
        "position_filled_size": str(filled),
        "active_mappings": active,
    }
    connection.execute(
        text("""
            INSERT INTO shadow_reconciliations
                (owner_id, position_id, mapping_id, execution_intent_id, result,
                 mismatch_codes, detail)
            VALUES (:owner, :p, :m, :intent, :result, :codes,
                    CAST(:detail AS jsonb))
        """),
        {"owner": m.owner_id, "p": position_id, "m": mapping_id,
         "intent": m.intent_id, "result": "MISMATCH" if codes else "MATCHED",
         "codes": codes, "detail": json.dumps(detail)},
    )
    if codes:
        LOG.warning("Shadow reconciliation mismatch intent=%s codes=%s",
                    m.intent_id, ",".join(codes))
        record_audit(
            connection,
            action=RECONCILIATION_MISMATCH_AUDIT,
            target=f"shadow_position:{position_id}",
            after={**detail, "codes": codes, "execution_mode": "SHADOW",
                   "execution_intent_id": str(m.intent_id)},
        )
    return tuple(codes)


def _advance_position(connection, m: Mutation, position_id: UUID,
                      mismatches: tuple[str, ...]) -> str:
    _, _, active, deferred = _position_totals(connection, position_id)
    current = position_status(connection, position_id)
    detail = {"exit_flag": m.exit_flag} if m.exit_flag else {}
    if active == 0:
        _position_event(connection, m, position_id, "EXIT_RECONCILING", detail)
        final = "EXIT_FAILED_CRITICAL" if mismatches else "CLOSED_CONFIRMED"
        _position_event(connection, m, position_id, final,
                        {"mismatch_codes": list(mismatches)})
        return final
    status = "REDUCE_PENDING" if deferred else "OPEN"
    if status != current:
        _position_event(connection, m, position_id, status, detail)
    return status


def record_mutation(
    connection,
    mutation: Mutation,
    market: MarketSnapshot | None,
    policy: FillPolicy | None = None,
) -> LedgerResult:
    """Simulate the fill and update the ledger. Caller holds the owner lock."""
    policy = policy or FillPolicy()
    ledger_before, position_id, mapping_id = _place(connection, mutation)
    fill_id = _fill(connection, mutation, position_id, mapping_id, market, policy)
    _mapping_event(connection, mutation, mapping_id, fill_id)
    mismatches = _reconcile(connection, mutation, ledger_before, position_id,
                            mapping_id)
    status = _advance_position(connection, mutation, position_id, mismatches)
    result = LedgerResult(position_id, mapping_id, fill_id, status, mismatches)
    _audit_and_alert(connection, mutation, result, policy)
    return result


def _audit_and_alert(connection, m: Mutation, result: LedgerResult,
                     policy: FillPolicy) -> None:
    """Section 63 audit and Section 62 alerts for one mirrored mutation."""
    action = m.part.action
    reversal = m.part.event.event_type == "REVERSAL"
    record_audit(
        connection,
        action=LEDGER_MUTATION_AUDIT[action],
        target=f"shadow_position:{result.position_id}",
        after={
            "execution_intent_id": str(m.intent_id),
            "position_id": str(result.position_id),
            "mapping_id": str(result.mapping_id),
            "fill_id": None if result.fill_id is None else str(result.fill_id),
            "source_event_id": str(m.part.event.id),
            "source_wallet": m.part.event.wallet,
            "asset": m.part.event.asset,
            "direction": m.direction,
            "reversal": reversal,
            "sizing_source": m.sizing_source,
            "attribution_before": None if m.before is None else m.before.record(),
            "attribution_after": None if m.after is None else m.after.record(),
            "position_status": result.position_status,
            "reconciliation": "MISMATCH" if result.mismatches else "MATCHED",
            "mismatch_codes": list(result.mismatches),
            "fill_model_version": policy.version,
            "execution_mode": "SHADOW",
        },
    )
    subject = f"shadow_position:{result.position_id}"
    key = str(m.intent_id)
    detail = {"execution_intent_id": key, "asset": m.part.event.asset,
              "reversal": reversal}
    A.raise_alert(connection, m.owner_id, A.ACTION_ALERT[action], key,
                  subject=subject, detail=detail)
    for code in result.mismatches:
        A.raise_alert(connection, m.owner_id, A.MISMATCH_ALERT[code], key,
                      subject=subject, detail={**detail, "mismatch_code": code})
    if result.mismatches:
        A.raise_alert(connection, m.owner_id, A.RECONCILIATION_FAILURE, key,
                      subject=subject,
                      detail={**detail, "mismatch_codes": list(result.mismatches)})
    if result.fill_id is not None:
        _reserve_alert(connection, m.owner_id)


def _reserve_alert(connection, owner_id: str) -> None:
    """RESERVE_PRESSURE once per capital configuration and reserve state."""
    row = connection.execute(text("""
        SELECT id, effective_from, authorized_trading_capital, allocation_mode,
               allocation_units, auto_profile
        FROM capital_configurations WHERE owner_id = :owner
        ORDER BY effective_from DESC, created_at DESC, id DESC LIMIT 1
    """), {"owner": owner_id}).one_or_none()
    if row is None:
        return
    from app.decision.capital import CapitalConfigInput, derive

    reserve = derive(CapitalConfigInput(
        authorized_trading_capital=row.authorized_trading_capital,
        allocation_mode=row.allocation_mode, allocation_units=row.allocation_units,
        auto_profile=row.auto_profile)).management_reserve
    used = reserve_usage(connection, owner_id, row.effective_from)
    state = reserve_status(reserve, used)
    if state in ("HIGH_USAGE", "EXHAUSTED"):
        A.raise_alert(connection, owner_id, A.RESERVE_PRESSURE, f"{row.id}:{state}",
                      subject=f"capital_configuration:{row.id}",
                      detail={"reserve_status": state, "used": str(used),
                              "reserve": str(reserve)})


# --------------------------------------------------------------------------
# Management Reserve usage (Section 52)
# --------------------------------------------------------------------------

RESERVE_STATES = ("AVAILABLE", "PARTIALLY_USED", "HIGH_USAGE", "EXHAUSTED")
HIGH_USAGE_SHARE = Decimal("0.5")


def reserve_status(reserve: Decimal, used: Decimal) -> str:
    """AVAILABLE when unused, EXHAUSTED at 100 %, HIGH_USAGE from 50 %."""
    if used <= 0:
        return "AVAILABLE"
    if reserve <= 0 or used >= reserve:
        return "EXHAUSTED"
    return "HIGH_USAGE" if used >= reserve * HIGH_USAGE_SHARE else "PARTIALLY_USED"


def reserve_usage(connection, owner_id: str, since: datetime) -> Decimal:
    """Simulated fees and execution buffer (slippage) since ``since``."""
    return connection.execute(
        text("""
            SELECT COALESCE(sum(fee_usd + slippage_usd), 0) FROM shadow_fills
            WHERE owner_id = :owner AND price_status = 'KNOWN'
              AND simulated_execution_at >= :since
        """),
        {"owner": owner_id, "since": since},
    ).scalar_one()
