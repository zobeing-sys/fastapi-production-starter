"""Testnet mirror of Shadow fills (Prompt 4 lot 5a).

The Shadow Decision Engine decides and records simulated fills. When the
operator turns the mirror on, each new Shadow fill of the owner becomes one
real Testnet order, through the same gates as a manual order
(``manual_orders.place_mirror_order``):

- the order's client order id comes from the fill's Execution Intent, and
  ``testnet_mirror_records`` holds one row per fill, so a decision is never
  sent twice, even across restarts;
- entries (OPEN, INCREASE) are sent only while fresh: an entry older than
  ``ENTRY_MAX_AGE`` is skipped, never replayed late;
- exits (REDUCE, FULL_CLOSE) are always sent, cut down to the open Testnet
  position and never refused for their value. When an exit cannot be sent
  for a passing reason (market data, position read, a busy lease, a closed
  gate), it is kept for the next pass and the pass stops there, so later
  fills never overtake it;
- the order is an IOC limit at the mid price moved by ``SLIPPAGE`` against
  us; an entry worth more than ``MAX_NOTIONAL_USD`` at that price is cut down
  to it (Testnet safety cap).

Everything is off unless ``TESTNET_MIRROR_ENABLED`` is exactly ``true`` (on
top of every manual-order gate).

Leverage (lot 5b): an entry uses the copied trader's own leverage and margin
mode, read just before the order (``app.execution.leverage``). When it cannot
be read, exceeds the Testnet maximum, or would change the setting of a
position another trader opened, the entry is skipped or refused, never sent
with another setting. Exits never change it.

New risk (blockers B3, B5): an entry is skipped while STOP NEW RISK is on,
while its trader is stopped (CLOSE & STOP TRADER), while the latest
Testnet reconciliation is not a current MATCH, or while Global Health is
not HEALTHY (SAFE_MODE, REQUIRES_REVIEW...) (``testnet_safety``). Exits
are never blocked by these.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import text

from app.execution import leverage as leverage_rules
from app.execution import manual_orders, orders, testnet_safety
from app.execution.manual_orders import (
    InfoTransport,
    ManualOrderRefused,
    ManualOrderRequest,
)
from app.execution.order_wire import OrderWireError, aggressive_limit_price

logger = logging.getLogger(__name__)

MIRROR_FLAG_ENV = "TESTNET_MIRROR_ENABLED"
ENTRY_MAX_AGE = timedelta(seconds=90)
SLIPPAGE = Decimal("0.01")
BATCH_SIZE = 20
ENTRY_ACTIONS = frozenset({"OPEN", "INCREASE"})

# The system is not ready: record nothing, stop the pass, try again later.
GATE_REASONS = frozenset({
    "submission_flag_off", "agent_key_missing", "agent_key_invalid",
    "agent_key_mismatch", "agent_not_approved", "testnet_execution_disabled",
    "worker_lease_busy", "worker_lease_not_held", "execution_lock_busy",
})
# Passing data problems: an exit waits for the next pass, an entry is skipped.
PASSING_REASONS = frozenset({"market_data_unavailable", "position_unavailable",
                             "trader_leverage_unavailable"})


def mirror_flag_enabled(environ=None) -> bool:
    env = os.environ if environ is None else environ
    return (env.get(MIRROR_FLAG_ENV) or "").strip() == "true"


@dataclass
class MirrorResult:
    submitted: int = 0
    skipped: int = 0
    refused: int = 0
    stopped_reason: str | None = None
    records: list[dict[str, Any]] = field(default_factory=list)


@dataclass(frozen=True)
class ShadowFill:
    sequence: int
    execution_intent_id: UUID
    source_event_id: UUID | None
    action: str
    side: str
    size: Decimal
    asset: str
    simulated_at: datetime
    trader_wallet: str | None = None


def testnet_account(connection, owner_id: str) -> UUID | None:
    """The owner's Testnet account that has an approved, active agent."""
    return connection.execute(
        text("""
            SELECT a.account_id FROM testnet_accounts a
            JOIN testnet_agent_wallets w ON w.account_id = a.account_id
            WHERE a.owner_id = :owner AND w.status = 'ACTIVE'
              AND w.last_verification = 'APPROVED'
            ORDER BY a.created_at LIMIT 1
        """),
        {"owner": owner_id},
    ).scalar_one_or_none()


def next_fills(connection, owner_id: str, *, now: datetime,
               limit: int = BATCH_SIZE) -> list[ShadowFill]:
    """The owner's Shadow fills after the last one the mirror looked at.

    Before the mirror has looked at any fill of the owner, only fills from
    the last ``ENTRY_MAX_AGE`` count: turning the mirror on never replays the
    Shadow history.
    """
    rows = connection.execute(
        text("""
            WITH mark AS (
                SELECT max(r.fill_sequence) AS seq
                FROM testnet_mirror_records r
                JOIN shadow_fills seen ON seen.sequence = r.fill_sequence
                WHERE seen.owner_id = :owner
            )
            SELECT f.sequence, f.execution_intent_id, i.source_event_id,
                   f.action, f.side, f.size, p.asset,
                   f.simulated_execution_at, e.wallet_address
            FROM shadow_fills f
            JOIN shadow_positions p ON p.position_id = f.position_id
            LEFT JOIN execution_intents i
                   ON i.execution_intent_id = f.execution_intent_id
            LEFT JOIN trader_position_events e ON e.id = i.source_event_id
            CROSS JOIN mark
            WHERE f.owner_id = :owner
              AND CASE WHEN mark.seq IS NULL
                       THEN f.simulated_execution_at >= :since
                       ELSE f.sequence > mark.seq END
            ORDER BY f.sequence
            LIMIT :limit
        """),
        {"owner": owner_id, "since": now - ENTRY_MAX_AGE, "limit": limit},
    ).all()
    return [ShadowFill(*row) for row in rows]


def _record(connection, fill: ShadowFill, account_id: UUID | None,
            outcome: str, reason: str | None, order: dict | None,
            detail: dict | None = None) -> dict[str, Any]:
    values = {
        "seq": fill.sequence, "intent": fill.execution_intent_id,
        "account": account_id, "asset": fill.asset.upper(),
        "action": fill.action, "side": fill.side, "size": fill.size,
        "outcome": outcome, "reason": reason,
        "cloid": order["client_order_id"] if order else None,
        "status": order["status"] if order else None,
        "detail": json.dumps(detail or {}),
    }
    connection.execute(
        text("""
            INSERT INTO testnet_mirror_records
                (fill_sequence, execution_intent_id, account_id, asset, action,
                 side, shadow_size, outcome, reason, client_order_id,
                 order_status, detail)
            VALUES (:seq, :intent, :account, :asset, :action, :side, :size,
                    :outcome, :reason, :cloid, :status, CAST(:detail AS jsonb))
        """),
        values,
    )
    return values


def _limit_price(fill: ShadowFill, is_buy: bool, *,
                 transport: InfoTransport | None) -> Decimal:
    snapshot = manual_orders.market_snapshot(fill.asset, transport=transport)
    if snapshot["mid"] is None:
        raise ManualOrderRefused("market_data_unavailable")
    try:
        return aggressive_limit_price(Decimal(snapshot["mid"]), is_buy=is_buy,
                                      slippage=SLIPPAGE,
                                      sz_decimals=snapshot["sz_decimals"])
    except OrderWireError as exc:
        raise ManualOrderRefused(f"order_invalid: {exc}") from exc


def _trader_setting(fill: ShadowFill, trader_info):
    if not fill.trader_wallet:
        raise ManualOrderRefused("trader_leverage_unavailable")
    try:
        return leverage_rules.trader_leverage(fill.trader_wallet, fill.asset,
                                              info=trader_info)
    except leverage_rules.LeverageUnavailable as exc:
        raise ManualOrderRefused(exc.reason) from exc


def mirror_pass(engine, *, owner_id: str, clock: Callable[[], datetime],
                environ=None, info_transport: InfoTransport | None = None,
                exchange_transport=None, trader_info=None,
                health_provider=None) -> MirrorResult:
    """Mirror the owner's new Shadow fills on Testnet, oldest first."""
    result = MirrorResult()
    if not mirror_flag_enabled(environ):
        result.stopped_reason = "mirror_flag_off"
        return result
    with engine.connect() as connection:
        account = testnet_account(connection, owner_id)
        fills = next_fills(connection, owner_id, now=clock())
    if account is None:
        result.stopped_reason = "no_testnet_account"
        return result

    for fill in fills:
        is_entry = fill.action in ENTRY_ACTIONS
        is_buy = fill.side == "BUY"
        if is_entry and clock() - fill.simulated_at > ENTRY_MAX_AGE:
            with engine.begin() as connection:
                result.records.append(_record(
                    connection, fill, account, "SKIPPED", "stale_entry", None))
            result.skipped += 1
            continue
        if is_entry:
            with engine.connect() as connection:
                blocked = testnet_safety.entry_block_reason(
                    connection, account, fill.trader_wallet, clock(),
                    health_provider=health_provider)
            if blocked is not None:
                # New risk is closed (emergency control, reconciliation):
                # the entry is skipped, later exits still go through.
                with engine.begin() as connection:
                    result.records.append(_record(
                        connection, fill, account, "SKIPPED", blocked, None))
                result.skipped += 1
                continue
        size, capped, setting = fill.size, False, None
        try:
            if is_entry:
                setting = _trader_setting(fill, trader_info)
            limit = _limit_price(fill, is_buy, transport=info_transport)
            if is_entry and size * limit > manual_orders.MAX_NOTIONAL_USD:
                # Testnet safety cap: the entry is cut down, never refused.
                size, capped = manual_orders.MAX_NOTIONAL_USD / limit, True
            order = manual_orders.place_mirror_order(
                engine,
                ManualOrderRequest(account_id=account, asset=fill.asset,
                                   is_buy=is_buy, size=size,
                                   limit_price=limit, event_type=fill.action,
                                   leverage=setting),
                intent=fill.execution_intent_id,
                source_event_id=fill.source_event_id, clock=clock,
                environ=environ, info_transport=info_transport,
                exchange_transport=exchange_transport)
        except ManualOrderRefused as exc:
            reason = exc.reason
            if reason == "order_not_submittable":
                # Sent before a restart: record the order that exists.
                with engine.connect() as connection:
                    order = manual_orders.order_view(
                        connection, orders.client_order_id(
                            "TESTNET", fill.execution_intent_id))
                if order is not None:
                    with engine.begin() as connection:
                        result.records.append(_record(
                            connection, fill, account, "SUBMITTED", None,
                            order, {"recovered": True}))
                    result.submitted += 1
                    continue
            gate = reason in GATE_REASONS or reason.startswith("clock_")
            if gate or (not is_entry and reason in PASSING_REASONS):
                # Not ready, or an exit that must not be lost: keep the fill.
                result.stopped_reason = reason
                logger.warning("testnet mirror paused at fill %s: %s",
                               fill.sequence, reason)
                return result
            outcome = "SKIPPED" if reason in PASSING_REASONS else "REFUSED"
            with engine.begin() as connection:
                result.records.append(_record(
                    connection, fill, account, outcome, reason, None,
                    setting.describe() if setting else None))
            if outcome == "SKIPPED":
                result.skipped += 1
            else:
                result.refused += 1
            continue
        with engine.begin() as connection:
            result.records.append(_record(
                connection, fill, account, "SUBMITTED", None, order,
                {"limit_price": str(limit), "capped_to_max_notional": capped,
                 **(setting.describe() if setting else {})}))
        result.submitted += 1
    return result
