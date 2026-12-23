"""Testnet reconciliation and emergency controls (Prompt 4 blockers B3, B5).

Reconciliation (B3) compares the real Testnet account with FomoCopy's own
ledger of it: every fill whose client order id is one of the account's
``execution_orders``. Per asset, the signed sum of those fills must equal the
position in ``clearinghouseState``. The result is stored in
``testnet_reconciliations``:

- MATCH: every asset agrees;
- MISMATCH: an asset differs (a position FomoCopy did not open, a missed or
  extra fill). A HIGH ``TESTNET_LEDGER_MISMATCH`` incident is opened and
  resolved by the next MATCH;
- UNVERIFIED: the account could not be read, or an order is in flight
  (SUBMITTED, ORDER_STATUS_UNKNOWN), so the two sides may not agree yet.

New Testnet risk (OPEN, INCREASE) is allowed only while the latest check is
MATCH and younger than ``RECONCILIATION_MAX_AGE``. Exits are never blocked by
it.

Emergency controls (B5) never wait for a risk gate:

- STOP NEW RISK: no new entry is mirrored on the account;
- CLOSE & STOP TRADER: the trader's new entries are no longer mirrored, and
  the Testnet size that came from the trader's copied orders is closed;
- CLOSE ALL: STOP NEW RISK, then every open Testnet position is closed.

Closes are reduce-only IOC orders through the ordinary Testnet order path
(flag, key, approved agent, worker lease, clock): Testnet only, never
Mainnet.
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

from sqlalchemy import text

from app.execution import manual_orders
from app.execution.manual_orders import ManualOrderRefused, ManualOrderRequest
from app.execution.testnet_info import TestnetInfoError, post_testnet_info
from app.services.audit_journal import record_audit
from app.services.service_incidents import (
    open_or_observe_incident,
    resolve_incident_by_key,
)

logger = logging.getLogger(__name__)

RECONCILIATION_MAX_AGE = timedelta(minutes=5)
OPEN_GATE = "OPEN_EVIDENCE_ONLY"  # the Shadow new-risk gate value when HEALTHY
RECONCILE_EVERY = timedelta(seconds=60)
FILLS_LOOKBACK = timedelta(minutes=5)
TOLERANCE = Decimal("0.00000001")
CLOSE_SLIPPAGE = Decimal("0.05")
# Testnet is not a monitored connection of its own; HIGH puts global health
# on WATCH (visible) without stopping Shadow signal capture.
INCIDENT_SERVICE = "backend"
INCIDENT_TYPE = "TESTNET_LEDGER_MISMATCH"
IN_FLIGHT = ("SUBMITTED", "ORDER_STATUS_UNKNOWN")

InfoTransport = Callable[[str, dict], object]


class AccountUnreadable(RuntimeError):
    """The Testnet account state or fills could not be read."""


def _decimal(value: object) -> Decimal | None:
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return number if number.is_finite() else None


def _master(connection, account_id: UUID) -> str | None:
    return connection.execute(
        text("SELECT testnet_master_address FROM testnet_accounts "
             "WHERE account_id = :a"), {"a": account_id}).scalar_one_or_none()


def read_positions(master: str, *, transport: InfoTransport | None = None
                   ) -> dict[str, Decimal]:
    """Signed open size per asset; refuses an unreadable or odd answer."""
    try:
        state = post_testnet_info({"type": "clearinghouseState", "user": master},
                                  transport=transport)
    except TestnetInfoError as exc:
        raise AccountUnreadable("account_state_unavailable") from exc
    entries = state.get("assetPositions") if isinstance(state, dict) else None
    if not isinstance(entries, list):
        raise AccountUnreadable("account_state_unexpected")
    positions: dict[str, Decimal] = {}
    for entry in entries:
        position = entry.get("position") if isinstance(entry, dict) else None
        size = _decimal(position.get("szi")) if isinstance(position, dict) else None
        if size is None:
            raise AccountUnreadable("account_state_unexpected")
        if size != 0:
            positions[str(position.get("coin", "")).upper()] = size
    return positions


def read_fills(master: str, since: datetime, *,
               transport: InfoTransport | None = None) -> list[dict]:
    try:
        fills = post_testnet_info(
            {"type": "userFillsByTime", "user": master,
             "startTime": int(since.timestamp() * 1000)}, transport=transport)
    except TestnetInfoError as exc:
        raise AccountUnreadable("fills_unavailable") from exc
    if not isinstance(fills, list) or not all(isinstance(f, dict) for f in fills):
        raise AccountUnreadable("fills_unexpected")
    return fills


def _signed(fill: dict) -> Decimal | None:
    size = _decimal(fill.get("sz"))
    side = fill.get("side")
    if size is None or side not in ("B", "A"):
        return None
    return size if side == "B" else -size


def ledger_sizes(fills: list[dict], cloids: set[str]
                 ) -> tuple[dict[str, Decimal], dict[str, Decimal]]:
    """Signed size per asset, and per client order id, of FomoCopy's fills."""
    per_asset: dict[str, Decimal] = {}
    per_cloid: dict[str, Decimal] = {}
    for fill in fills:
        cloid = fill.get("cloid")
        if cloid not in cloids:
            continue
        signed = _signed(fill)
        if signed is None:
            raise AccountUnreadable("fills_unexpected")
        asset = str(fill.get("coin", "")).upper()
        per_asset[asset] = per_asset.get(asset, Decimal(0)) + signed
        per_cloid[cloid] = per_cloid.get(cloid, Decimal(0)) + signed
    return per_asset, per_cloid


@dataclass
class Reconciliation:
    status: str
    reason: str | None = None
    detail: dict[str, Any] = field(default_factory=dict)


def _account_orders(connection, account_id: UUID) -> list[dict]:
    return [dict(r) for r in connection.execute(text("""
        SELECT o.client_order_id, o.asset, o.status, o.created_at,
               e.wallet_address
        FROM execution_orders o
        LEFT JOIN trader_position_events e ON e.id = o.source_event_id
        WHERE o.account_id = :a AND o.environment = 'TESTNET'
    """), {"a": account_id}).mappings().all()]


def compare(account_id: UUID, master: str, account_orders: list[dict], *,
            now: datetime, transport: InfoTransport | None = None
            ) -> Reconciliation:
    """Pure comparison of the Testnet account with FomoCopy's order ledger."""
    try:
        positions = read_positions(master, transport=transport)
        if account_orders:
            since = min(o["created_at"] for o in account_orders) - FILLS_LOOKBACK
            fills = read_fills(master, since, transport=transport)
        else:
            fills = []
        ledger, _ = ledger_sizes(fills, {o["client_order_id"]
                                         for o in account_orders})
    except AccountUnreadable as exc:
        return Reconciliation("UNVERIFIED", str(exc))
    differences = {}
    for asset in sorted(set(positions) | set(ledger)):
        actual = positions.get(asset, Decimal(0))
        expected = ledger.get(asset, Decimal(0))
        if abs(actual - expected) > TOLERANCE:
            differences[asset] = {"account": str(actual), "ledger": str(expected)}
    detail = {"positions": {a: str(s) for a, s in positions.items()},
              "ledger": {a: str(s) for a, s in ledger.items() if s != 0},
              "fills_read": len(fills)}
    in_flight = [o["client_order_id"] for o in account_orders
                 if o["status"] in IN_FLIGHT]
    if differences and in_flight:
        return Reconciliation("UNVERIFIED", "orders_in_flight",
                              {**detail, "differences": differences,
                               "in_flight": in_flight})
    if differences:
        return Reconciliation("MISMATCH", "ledger_differs_from_account",
                              {**detail, "differences": differences})
    return Reconciliation("MATCH", None, detail)


def reconcile(engine, account_id: UUID, *, now: datetime,
              transport: InfoTransport | None = None) -> Reconciliation:
    """Check the account, store the result, open or resolve the incident."""
    with engine.connect() as connection:
        master = _master(connection, account_id)
        account_orders = _account_orders(connection, account_id)
    if master is None:
        raise LookupError("Unknown Testnet account")
    result = compare(account_id, master, account_orders, now=now,
                     transport=transport)
    key = f"{INCIDENT_SERVICE}:{INCIDENT_TYPE}"
    with engine.begin() as connection:
        connection.execute(text("""
            INSERT INTO testnet_reconciliations
                (account_id, status, reason, detail, checked_at)
            VALUES (:a, :s, :r, CAST(:d AS jsonb), :t)
        """), {"a": account_id, "s": result.status, "r": result.reason,
               "d": json.dumps(result.detail), "t": now})
        if result.status == "MISMATCH":
            open_or_observe_incident(
                connection, service=INCIDENT_SERVICE, incident_type=INCIDENT_TYPE,
                severity="HIGH",
                evidence={"account_id": str(account_id), **result.detail},
                observed_at=now)
        elif result.status == "MATCH":
            resolve_incident_by_key(
                connection, incident_key=key,
                evidence={"account_id": str(account_id), "status": "MATCH"},
                resolved_at=now)
    return result


def latest_reconciliation(connection, account_id: UUID) -> dict | None:
    row = connection.execute(text("""
        SELECT status, reason, detail, checked_at FROM testnet_reconciliations
        WHERE account_id = :a ORDER BY checked_at DESC LIMIT 1
    """), {"a": account_id}).mappings().first()
    return None if row is None else dict(row)


def reconcile_due(connection, account_id: UUID, now: datetime) -> bool:
    latest = latest_reconciliation(connection, account_id)
    return latest is None or now - latest["checked_at"] >= RECONCILE_EVERY


# --- gates for new risk -----------------------------------------------------


def default_health(connection, now: datetime) -> dict:
    """Global Health as the Shadow Decision Engine reads it."""
    from app.decision.pipeline import default_health as shadow_health

    return shadow_health(connection, now)


def entry_block_reason(connection, account_id: UUID, trader_wallet: str | None,
                       now: datetime, *, health_provider=None) -> str | None:
    """Why a new Testnet entry must not be sent now; None when it may.

    Global Health is read again here, not only by the Shadow decision a few
    seconds earlier: SAFE_MODE or REQUIRES_REVIEW blocks new Testnet risk
    (Prompt 4 Safe Mode row). Exits never call this.
    """
    stopped = connection.execute(text(
        "SELECT stop_new_risk FROM testnet_risk_controls WHERE account_id = :a"),
        {"a": account_id}).scalar_one_or_none()
    if stopped:
        return "new_risk_stopped"
    if trader_wallet and connection.execute(text("""
        SELECT 1 FROM testnet_stopped_traders
        WHERE account_id = :a AND wallet_address = :w
    """), {"a": account_id, "w": trader_wallet.lower()}).first():
        return "trader_stopped"
    latest = latest_reconciliation(connection, account_id)
    if latest is None or now - latest["checked_at"] > RECONCILIATION_MAX_AGE:
        return "reconciliation_not_current"
    if latest["status"] != "MATCH":
        return f"reconciliation_{latest['status'].lower()}"
    health = (health_provider or default_health)(connection, now)
    if health.get("new_risk_gate") != OPEN_GATE:
        return f"global_health_{str(health.get('state') or 'unknown').lower()}"
    return None


# --- emergency controls -----------------------------------------------------


def set_stop_new_risk(connection, account_id: UUID, *, stopped: bool,
                      actor: str, reason: str | None) -> None:
    connection.execute(text("""
        INSERT INTO testnet_risk_controls (account_id, stop_new_risk, reason,
                                           actor, updated_at)
        VALUES (:a, :s, :r, :actor, now())
        ON CONFLICT (account_id) DO UPDATE SET
            stop_new_risk = EXCLUDED.stop_new_risk, reason = EXCLUDED.reason,
            actor = EXCLUDED.actor, updated_at = now()
    """), {"a": account_id, "s": stopped, "r": reason, "actor": actor})
    record_audit(connection,
                 action="TESTNET_STOP_NEW_RISK_ON" if stopped
                 else "TESTNET_STOP_NEW_RISK_OFF",
                 target=f"testnet_account:{account_id}",
                 after={"stop_new_risk": stopped, "reason": reason,
                        "actor": actor})


def stop_trader(connection, account_id: UUID, wallet: str, *,
                actor: str) -> None:
    connection.execute(text("""
        INSERT INTO testnet_stopped_traders (account_id, wallet_address, actor)
        VALUES (:a, :w, :actor) ON CONFLICT DO NOTHING
    """), {"a": account_id, "w": wallet.lower(), "actor": actor})
    record_audit(connection, action="TESTNET_TRADER_STOPPED",
                 target=f"testnet_account:{account_id}",
                 after={"wallet_address": wallet.lower(), "actor": actor})


def resume_trader(connection, account_id: UUID, wallet: str, *,
                  actor: str) -> bool:
    removed = connection.execute(text("""
        DELETE FROM testnet_stopped_traders
        WHERE account_id = :a AND wallet_address = :w
    """), {"a": account_id, "w": wallet.lower()}).rowcount
    if removed:
        record_audit(connection, action="TESTNET_TRADER_RESUMED",
                     target=f"testnet_account:{account_id}",
                     after={"wallet_address": wallet.lower(), "actor": actor})
    return bool(removed)


def _close_one(engine, account_id: UUID, asset: str, position: Decimal,
               size: Decimal, *, clock, environ, info_transport,
               exchange_transport) -> dict:
    """One reduce-only IOC close of ``size`` against ``position``."""
    is_buy = position < 0
    try:
        snapshot = manual_orders.market_snapshot(asset, transport=info_transport)
        mid = _decimal(snapshot.get("mid"))
        if mid is None or mid <= 0:
            raise ManualOrderRefused("market_data_unavailable")
        limit = mid * (1 + CLOSE_SLIPPAGE) if is_buy else mid * (1 - CLOSE_SLIPPAGE)
        order = manual_orders.place_emergency_close(
            engine, ManualOrderRequest(account_id=account_id, asset=asset,
                                       is_buy=is_buy, size=size,
                                       limit_price=limit,
                                       event_type="FULL_CLOSE"),
            intent=uuid.uuid4(), clock=clock, environ=environ,
            info_transport=info_transport,
            exchange_transport=exchange_transport)
    except ManualOrderRefused as exc:
        return {"asset": asset, "size": str(size), "outcome": "REFUSED",
                "reason": exc.reason}
    return {"asset": asset, "size": str(size), "outcome": "SUBMITTED",
            "client_order_id": order["client_order_id"],
            "status": order["status"]}


def close_all(engine, account_id: UUID, *, actor: str, clock,
              environ=None, info_transport=None,
              exchange_transport=None) -> dict:
    """STOP NEW RISK, then close every open Testnet position."""
    with engine.begin() as connection:
        set_stop_new_risk(connection, account_id, stopped=True, actor=actor,
                          reason="CLOSE_ALL")
        master = _master(connection, account_id)
    if master is None:
        raise LookupError("Unknown Testnet account")
    try:
        positions = read_positions(master, transport=info_transport)
    except AccountUnreadable as exc:
        return {"stop_new_risk": True, "closes": [], "reason": str(exc)}
    closes = [_close_one(engine, account_id, asset, size, abs(size),
                         clock=clock, environ=environ,
                         info_transport=info_transport,
                         exchange_transport=exchange_transport)
              for asset, size in sorted(positions.items())]
    with engine.begin() as connection:
        record_audit(connection, action="TESTNET_CLOSE_ALL",
                     target=f"testnet_account:{account_id}",
                     after={"actor": actor, "closes": closes})
    return {"stop_new_risk": True, "closes": closes, "reason": None}


def close_and_stop_trader(engine, account_id: UUID, wallet: str, *,
                          actor: str, clock, environ=None,
                          info_transport=None,
                          exchange_transport=None) -> dict:
    """Stop copying ``wallet`` and close the Testnet size its copies opened.

    The trader's share of an asset is the signed sum of the fills of orders
    copied from the trader, never more than the open position (other copied
    traders may share the asset).
    """
    wallet = wallet.lower()
    with engine.begin() as connection:
        stop_trader(connection, account_id, wallet, actor=actor)
        master = _master(connection, account_id)
        account_orders = _account_orders(connection, account_id)
    if master is None:
        raise LookupError("Unknown Testnet account")
    mine = [o for o in account_orders
            if (o["wallet_address"] or "").lower() == wallet]
    try:
        positions = read_positions(master, transport=info_transport)
        fills = (read_fills(master, min(o["created_at"] for o in mine)
                            - FILLS_LOOKBACK, transport=info_transport)
                 if mine else [])
        share, _ = ledger_sizes(fills, {o["client_order_id"] for o in mine})
    except AccountUnreadable as exc:
        return {"trader_stopped": True, "closes": [], "reason": str(exc)}
    closes = []
    for asset, owned in sorted(share.items()):
        position = positions.get(asset, Decimal(0))
        if owned == 0 or position == 0 or (owned > 0) != (position > 0):
            continue
        size = min(abs(owned), abs(position))
        closes.append(_close_one(engine, account_id, asset, position, size,
                                 clock=clock, environ=environ,
                                 info_transport=info_transport,
                                 exchange_transport=exchange_transport))
    with engine.begin() as connection:
        record_audit(connection, action="TESTNET_CLOSE_AND_STOP_TRADER",
                     target=f"testnet_account:{account_id}",
                     after={"actor": actor, "wallet_address": wallet,
                            "closes": closes})
    return {"trader_stopped": True, "closes": closes, "reason": None}
