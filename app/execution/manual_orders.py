"""Manual single Testnet order and order evidence (Prompt 4 batch 4).

The only caller of the Testnet order path. An operator asks, through a
service-token route, for ONE order on ONE account; nothing loops, retries or
copies a trader. Every gate of ``testnet_exchange`` still applies, and this
module adds its own before anything is written:

- the submission flag is on and the Testnet key is configured;
- TESTNET execution is enabled by the operator in the database;
- the account's Agent Wallet is ACTIVE, last verified APPROVED, and its
  address is the address of the configured key;
- the event is OPEN, REDUCE or FULL_CLOSE, and the order value (size times
  limit price) is at most ``MAX_NOTIONAL_USD``;
- the asset exists in the Testnet perpetuals universe;
- a REDUCE or FULL_CLOSE goes against the account's open position on that
  asset and is no larger than it (read from public Testnet data, refused when
  the position cannot be read). Reduce-only on the exchange stays on as well.

Each request is its own Execution Intent with a fresh client order id, sent
once as an IOC limit order. The worker lease of the account is taken for the
request and given back after it, so two manual orders on one account never
run at the same time.

``refresh_order`` reads public Testnet evidence for an order whose result is
not known (``ORDER_STATUS_UNKNOWN``, or SUBMITTED for longer than
``STUCK_SUBMITTED_AFTER``) and applies ``orders.resolve_unknown``. It never
sends anything to the exchange.
"""

from __future__ import annotations

import logging
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

from sqlalchemy import text

from app.execution import leverage as leverage_rules
from app.execution import locks, orders, testnet_exchange
from app.execution.credentials import CredentialError, load_testnet_agent_key
from app.execution.environment import ExecutionDisabled, require_execution_enabled
from app.execution.order_wire import AssetSpec, OrderWireError, build_order
from app.execution.testnet_info import TestnetInfoError, post_testnet_info
from app.execution.testnet_signer import TestnetSigner

logger = logging.getLogger(__name__)

MANUAL_EVENTS = frozenset({"OPEN", "REDUCE", "FULL_CLOSE"})
MIRROR_EVENTS = frozenset({"OPEN", "INCREASE", "REDUCE", "FULL_CLOSE"})
REDUCING_EVENTS = frozenset({"REDUCE", "FULL_CLOSE"})
MAX_NOTIONAL_USD = Decimal("100")
LEASE_TTL = timedelta(seconds=60)
STUCK_SUBMITTED_AFTER = timedelta(minutes=2)
FILLS_LOOKBACK = timedelta(minutes=1)
KNOWN_ORDER_STATUSES = frozenset({"open", "filled", "canceled", "rejected"})

CLOID = re.compile(r"^0x[0-9a-f]{32}$")

InfoTransport = Callable[[str, dict], object]


class ManualOrderRefused(RuntimeError):
    """The request was refused before or at the gates; nothing was sent."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class ManualOrderRequest:
    account_id: UUID
    asset: str
    is_buy: bool
    size: Decimal
    limit_price: Decimal
    event_type: str = "OPEN"
    # Mirror entries only (lot 5b): the copied trader's setting, applied on
    # Testnet before the order; None keeps the account's current setting.
    leverage: Any = None


# --- public market data -----------------------------------------------------


def load_asset(name: str, *, transport: InfoTransport | None = None) -> AssetSpec:
    """The Testnet perpetual called ``name`` (its index is its universe slot)."""
    try:
        meta = post_testnet_info({"type": "meta"}, transport=transport)
    except TestnetInfoError as exc:
        raise ManualOrderRefused("market_data_unavailable") from exc
    universe = meta.get("universe") if isinstance(meta, dict) else None
    if not isinstance(universe, list):
        raise ManualOrderRefused("market_data_unavailable")
    wanted = name.strip().upper()
    for index, entry in enumerate(universe):
        if isinstance(entry, dict) and str(entry.get("name", "")).upper() == wanted:
            if entry.get("isDelisted"):
                raise ManualOrderRefused("asset_delisted")
            decimals = entry.get("szDecimals")
            if isinstance(decimals, bool) or not isinstance(decimals, int):
                raise ManualOrderRefused("market_data_unavailable")
            try:
                return AssetSpec(index=index, name=wanted, sz_decimals=decimals)
            except OrderWireError as exc:
                raise ManualOrderRefused("market_data_unavailable") from exc
    raise ManualOrderRefused("unknown_asset")


def market_snapshot(name: str, *,
                    transport: InfoTransport | None = None) -> dict[str, Any]:
    """Index, size decimals and mid price of one Testnet perpetual."""
    asset = load_asset(name, transport=transport)
    try:
        mids = post_testnet_info({"type": "allMids"}, transport=transport)
    except TestnetInfoError:
        mids = None
    mid = mids.get(asset.name) if isinstance(mids, dict) else None
    return {"asset": asset.name, "index": asset.index,
            "sz_decimals": asset.sz_decimals,
            "mid": str(mid) if isinstance(mid, str | int | float) else None}


# --- manual order -----------------------------------------------------------


def _agent_address(connection, account_id: UUID) -> str | None:
    return connection.execute(
        text("""
            SELECT testnet_agent_address FROM testnet_agent_wallets
            WHERE account_id = :account AND status = 'ACTIVE'
              AND last_verification = 'APPROVED'
        """),
        {"account": account_id},
    ).scalar_one_or_none()


def _master_address(connection, account_id: UUID) -> str | None:
    return connection.execute(
        text("SELECT testnet_master_address FROM testnet_accounts "
             "WHERE account_id = :account"),
        {"account": account_id},
    ).scalar_one_or_none()


def open_position_size(master: str, asset: str, *,
                       transport: InfoTransport | None = None) -> Decimal:
    """Signed size of ``master``'s position on ``asset`` (0 when flat).

    Positive is long, negative is short. Refuses when the public state
    cannot be read or does not have the expected shape.
    """
    try:
        state = post_testnet_info({"type": "clearinghouseState", "user": master},
                                  transport=transport)
    except TestnetInfoError as exc:
        raise ManualOrderRefused("position_unavailable") from exc
    positions = state.get("assetPositions") if isinstance(state, dict) else None
    if not isinstance(positions, list):
        raise ManualOrderRefused("position_unavailable")
    for entry in positions:
        position = entry.get("position") if isinstance(entry, dict) else None
        if not isinstance(position, dict):
            raise ManualOrderRefused("position_unavailable")
        if str(position.get("coin", "")).upper() != asset:
            continue
        size = _decimal(position.get("szi"))
        if size is None:
            raise ManualOrderRefused("position_unavailable")
        return size
    return Decimal(0)


def check_reduces_position(position: Decimal, *, is_buy: bool,
                           size: Decimal) -> None:
    """A reducing order must go against ``position`` and not exceed it."""
    if position == 0:
        raise ManualOrderRefused("no_open_position")
    if (position > 0) == is_buy:
        raise ManualOrderRefused("side_does_not_reduce_position")
    if size > abs(position):
        raise ManualOrderRefused("size_above_position")


def _check_leverage(setting, master: str, asset: str, *,
                    transport: InfoTransport | None) -> None:
    """Refuse a setting we could only apply by changing it or another's."""
    try:
        if setting.value > leverage_rules.testnet_max_leverage(
                asset, transport=transport):
            raise ManualOrderRefused("leverage_above_testnet_max")
        current = leverage_rules.testnet_position_leverage(
            master, asset, transport=transport)
    except leverage_rules.LeverageUnavailable as exc:
        raise ManualOrderRefused(exc.reason) from exc
    if current is not None and current != setting:
        raise ManualOrderRefused("leverage_conflict_open_position")


def _apply_leverage(engine, request: ManualOrderRequest, asset: AssetSpec,
                    setting, *, signer: TestnetSigner, holder: str,
                    clock: Callable[[], datetime], environ,
                    exchange_transport) -> None:
    try:
        testnet_exchange.set_testnet_leverage(
            engine, account_id=request.account_id, asset_index=asset.index,
            asset=asset.name, setting=setting, signer=signer, holder=holder,
            clock=clock, transport=exchange_transport, environ=environ)
    except testnet_exchange.ExchangeTransportError as exc:
        # The setting is unknown now: the entry must not follow.
        raise ManualOrderRefused("leverage_update_unknown") from exc
    except ExecutionDisabled as exc:
        raise ManualOrderRefused("testnet_execution_disabled") from exc


def _signer(environ) -> TestnetSigner:
    try:
        key = load_testnet_agent_key(environ)
    except CredentialError as exc:
        # The message names only the shape problem, never the key itself.
        logger.warning("testnet agent key rejected: %s", exc)
        raise ManualOrderRefused("agent_key_invalid") from exc
    if key is None:
        raise ManualOrderRefused("agent_key_missing")
    return TestnetSigner(key)


def order_view(connection, cloid: str) -> dict[str, Any] | None:
    row = connection.execute(
        text("""
            SELECT client_order_id, account_id, asset, event_type, status,
                   submitted_at, exchange_oid, exchange_detail, unknown_reason,
                   resolution, created_at, updated_at
            FROM execution_orders WHERE client_order_id = :c
        """),
        {"c": cloid},
    ).mappings().one_or_none()
    return None if row is None else dict(row)


def place_manual_order(engine, request: ManualOrderRequest, *,
                       clock: Callable[[], datetime], environ=None,
                       info_transport: InfoTransport | None = None,
                       exchange_transport=None) -> dict[str, Any]:
    """Send ONE IOC order for ``request``; return the stored order."""
    return _place(engine, request, intent=uuid.uuid4(), source_event_id=None,
                  allowed_events=MANUAL_EVENTS, clamp_exit_to_position=False,
                  cap_exits=True, holder_prefix="manual", clock=clock, environ=environ,
                  info_transport=info_transport,
                  exchange_transport=exchange_transport)


def place_mirror_order(engine, request: ManualOrderRequest, *,
                       intent: UUID, source_event_id: UUID | None,
                       clock: Callable[[], datetime], environ=None,
                       info_transport: InfoTransport | None = None,
                       exchange_transport=None) -> dict[str, Any]:
    """Send the Testnet order that mirrors one Shadow Execution Intent.

    Same gates as a manual order. The client order id comes from ``intent``,
    so one decision can never become two orders. An exit larger than the
    open Testnet position is cut down to it (the position can be shared by
    several copied traders on one asset), and exits are never refused for
    their value: only entries are capped at ``MAX_NOTIONAL_USD``.
    """
    return _place(engine, request, intent=intent,
                  source_event_id=source_event_id,
                  allowed_events=MIRROR_EVENTS, clamp_exit_to_position=True,
                  cap_exits=False, holder_prefix="mirror", clock=clock, environ=environ,
                  info_transport=info_transport,
                  exchange_transport=exchange_transport)


def place_emergency_close(engine, request: ManualOrderRequest, *,
                          intent: UUID, clock: Callable[[], datetime],
                          environ=None,
                          info_transport: InfoTransport | None = None,
                          exchange_transport=None) -> dict[str, Any]:
    """One reduce-only close for CLOSE ALL or CLOSE & STOP TRADER.

    Only FULL_CLOSE, cut down to the open position, never refused for its
    value. Every Testnet order gate still applies.
    """
    return _place(engine, request, intent=intent, source_event_id=None,
                  allowed_events=frozenset({"FULL_CLOSE"}),
                  clamp_exit_to_position=True, cap_exits=False,
                  holder_prefix="emergency", clock=clock, environ=environ,
                  info_transport=info_transport,
                  exchange_transport=exchange_transport)


def _place(engine, request: ManualOrderRequest, *, intent: UUID,
           source_event_id: UUID | None, allowed_events: frozenset[str],
           clamp_exit_to_position: bool, cap_exits: bool,
           holder_prefix: str,
           clock: Callable[[], datetime], environ,
           info_transport: InfoTransport | None,
           exchange_transport) -> dict[str, Any]:
    if not testnet_exchange.submission_flag_enabled(environ):
        raise ManualOrderRefused("submission_flag_off")
    signer = _signer(environ)
    if request.event_type not in allowed_events:
        raise ManualOrderRefused("event_type_not_allowed")
    with engine.connect() as connection:
        try:
            require_execution_enabled(connection, "TESTNET")
        except ExecutionDisabled as exc:
            raise ManualOrderRefused("testnet_execution_disabled") from exc
        agent = _agent_address(connection, request.account_id)
        master = _master_address(connection, request.account_id)
    if agent is None or master is None:
        raise ManualOrderRefused("agent_not_approved")
    if agent.lower() != signer.address:
        raise ManualOrderRefused("agent_key_mismatch")

    asset = load_asset(request.asset, transport=info_transport)
    size = request.size
    if request.event_type in REDUCING_EVENTS:
        position = open_position_size(master, asset.name,
                                      transport=info_transport)
        if clamp_exit_to_position and position != 0:
            size = min(size, abs(position))
        check_reduces_position(position, is_buy=request.is_buy, size=size)
    cloid = orders.client_order_id("TESTNET", intent)
    try:
        order = build_order(request.event_type, asset=asset,
                            is_buy=request.is_buy, size=size,
                            limit_price=request.limit_price, cloid=cloid)
    except OrderWireError as exc:
        raise ManualOrderRefused(f"order_invalid: {exc}") from exc
    is_exit = request.event_type in REDUCING_EVENTS
    if (cap_exits or not is_exit) and \
            order.size * order.limit_price > MAX_NOTIONAL_USD:
        raise ManualOrderRefused("notional_above_cap")
    leverage = None if is_exit else request.leverage
    if leverage is not None:
        _check_leverage(leverage, master, asset.name, transport=info_transport)

    holder = f"{holder_prefix}:{intent}"
    with engine.begin() as connection:
        if not locks.acquire_worker_lease(connection,
                                          account_id=request.account_id,
                                          holder=holder, now=clock(),
                                          ttl=LEASE_TTL):
            raise ManualOrderRefused("worker_lease_busy")
    try:
        if leverage is not None:
            _apply_leverage(engine, request, asset, leverage, signer=signer,
                            holder=holder, clock=clock, environ=environ,
                            exchange_transport=exchange_transport)
        with engine.begin() as connection:
            orders.register_order(
                connection, execution_intent_id=intent,
                event_type=request.event_type,
                source_event_id=source_event_id or intent,
                account_id=request.account_id, asset=asset.name,
                copy_relationship_id=None)
        testnet_exchange.submit_testnet_order(
            engine, order=order, signer=signer, holder=holder, clock=clock,
            transport=exchange_transport, environ=environ)
    except testnet_exchange.SubmissionBlocked as exc:
        raise ManualOrderRefused(exc.reason) from exc
    except orders.OrderNotSubmittable as exc:
        raise ManualOrderRefused("order_not_submittable") from exc
    finally:
        with engine.begin() as connection:
            locks.release_worker_lease(connection,
                                       account_id=request.account_id,
                                       holder=holder)
    with engine.connect() as connection:
        return order_view(connection, cloid)


# --- order evidence ---------------------------------------------------------


def _decimal(value: object) -> Decimal | None:
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return number if number.is_finite() else None


def normalise_order_status(status: object) -> str | None:
    """Fold Hyperliquid's detailed order statuses into the four we classify."""
    if not isinstance(status, str):
        return None
    if status in KNOWN_ORDER_STATUSES or status == "unknownOid":
        return status
    if status.endswith("Canceled") or status == "scheduledCancel":
        return "canceled"
    if status.endswith("Rejected"):
        return "rejected"
    return status  # unrecognised: classify keeps the order UNKNOWN


def gather_evidence(master: str, cloid: str, asset: str, since: datetime, *,
                    transport: InfoTransport | None = None
                    ) -> orders.ExchangeEvidence:
    """Public Testnet evidence for one client order id; None when unreadable."""
    order_status: str | None = None
    filled: float | None = None
    try:
        answer = post_testnet_info(
            {"type": "orderStatus", "user": master, "oid": cloid},
            transport=transport)
    except TestnetInfoError:
        answer = None
    if isinstance(answer, dict) and answer.get("status") == "unknownOid":
        order_status = "unknownOid"
    elif isinstance(answer, dict) and answer.get("status") == "order":
        wrapper = answer.get("order")
        if isinstance(wrapper, dict) and isinstance(wrapper.get("order"), dict):
            order_status = normalise_order_status(wrapper.get("status"))
            detail = wrapper["order"]
            original, remaining = (_decimal(detail.get("origSz")),
                                   _decimal(detail.get("sz")))
            if original is not None and remaining is not None:
                filled = float(original - remaining)

    position_changed: bool | None = None
    try:
        fills = post_testnet_info(
            {"type": "userFillsByTime", "user": master,
             "startTime": int((since - FILLS_LOOKBACK).timestamp() * 1000)},
            transport=transport)
    except TestnetInfoError:
        fills = None
    if isinstance(fills, list) and all(isinstance(f, dict) for f in fills):
        on_asset = [f for f in fills if str(f.get("coin", "")).upper() == asset]
        position_changed = bool(on_asset)
        if order_status == "unknownOid":
            sizes = [_decimal(f.get("sz")) for f in on_asset
                     if f.get("cloid") == cloid]
            filled = (None if any(s is None for s in sizes)
                      else float(sum(sizes, Decimal(0))))
    return orders.ExchangeEvidence(order_status=order_status,
                                   filled_size=filled,
                                   position_changed=position_changed)


def refresh_order(engine, cloid: str, *, clock: Callable[[], datetime],
                  transport: InfoTransport | None = None) -> dict[str, Any]:
    """Resolve an order whose result is not known; read-only on the exchange."""
    with engine.connect() as connection:
        row = connection.execute(
            text("""
                SELECT o.status, o.asset, o.submitted_at, o.created_at,
                       a.testnet_master_address
                FROM execution_orders o
                JOIN testnet_accounts a ON a.account_id = o.account_id
                WHERE o.client_order_id = :c
            """),
            {"c": cloid},
        ).mappings().one_or_none()
    if row is None:
        raise LookupError("Unknown client order id")
    now = clock()
    status = row["status"]
    if status == "SUBMITTED" and now - row["submitted_at"] > STUCK_SUBMITTED_AFTER:
        with engine.begin() as connection:
            orders.mark_unknown(connection, cloid, "WORKER_CRASH", now)
        status = orders.ORDER_STATUS_UNKNOWN
    resolution = None
    if status == orders.ORDER_STATUS_UNKNOWN:
        evidence = gather_evidence(
            row["testnet_master_address"], cloid, row["asset"],
            row["submitted_at"] or row["created_at"], transport=transport)
        with engine.begin() as connection:
            resolution = orders.resolve_unknown(connection, cloid, evidence,
                                                clock())
    with engine.connect() as connection:
        view = order_view(connection, cloid)
    view["resolution_attempt"] = None if resolution is None else {
        "status": resolution.status, "retry_allowed": resolution.retry_allowed,
        "reason": resolution.reason}
    return view
