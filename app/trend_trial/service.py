"""Trend trial: daily signals, alerts, and the owner's one-click execution.

Flow
- ``record_signals`` (trader-discovery, once a day after the trend paper
  run) stores each coin's side and raises an alert when it changes (or the
  first time). An older PENDING alert for the coin is SUPERSEDED.
- ``execute_alert`` (owner click) brings the coin to the alert's side: a
  reduce-only close of an opposite position, then 1x isolated leverage and
  one IOC open of ``STAKE_USD``. Every order is recorded before it is sent.
- ``close_all`` (owner click) reduce-only closes BTC and ETH and pauses.
- ``preflight`` reads the account and signs what a click would send, without
  sending anything.

Hard limits (code, not configuration): BTC and ETH only, 25 USD per opening
order (27 USD with rounding and slippage), 1x isolated, IOC only, opening
refused below 35 USD of account value. Sending is refused unless
``TREND_TRIAL_MAINNET_ENABLED=true`` and the Agent Wallet is approved for
the enrolled account.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from collections.abc import Callable
from datetime import UTC, date, datetime
from decimal import Decimal

from sqlalchemy import text

from app.execution.order_wire import (
    AssetSpec,
    aggressive_limit_price,
    build_order,
    order_action,
    round_size,
)
from app.services.audit_journal import record_audit
from app.trend_trial import exchange
from app.trend_trial.signer import TrendSigner, load_signer, recover

COINS = ("BTC", "ETH")
STAKE_USD = Decimal("25")
MAX_NOTIONAL_USD = Decimal("27")
SLIPPAGE = Decimal("0.01")
STOP_EQUITY_USD = Decimal("35")
LEVERAGE = 1
SIDES = ("LONG", "SHORT")
ENABLED_ENV = "TREND_TRIAL_MAINNET_ENABLED"
ADDRESS = re.compile(r"^0x[0-9a-f]{40}$")
BUSY_SECONDS = 120

_nonce_lock = threading.Lock()
_last_nonce = 0


class Refused(RuntimeError):
    def __init__(self, reason: str, detail: dict | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.detail = detail or {}


def sending_enabled(environ=None) -> bool:
    env = os.environ if environ is None else environ
    return (env.get(ENABLED_ENV) or "").strip().lower() == "true"


def _nonce(now_ms: int) -> int:
    global _last_nonce
    with _nonce_lock:
        _last_nonce = max(_last_nonce + 1, now_ms)
        return _last_nonce


def _now_ms() -> int:
    return int(time.time() * 1000)


# --- signals and alerts ------------------------------------------------------


def record_signals(engine, day: date, positions: dict[str, str]) -> list[int]:
    """Store today's sides; return the ids of the alerts raised."""
    raised = []
    with engine.begin() as c:
        for coin in COINS:
            side = positions.get(coin)
            if side not in SIDES:
                continue
            previous = c.execute(text("""
                SELECT side FROM trend_trial_signals WHERE coin = :coin
                ORDER BY signal_day DESC LIMIT 1"""), {"coin": coin}).scalar()
            inserted = c.execute(text("""
                INSERT INTO trend_trial_signals (signal_day, coin, side)
                VALUES (:day, :coin, :side) ON CONFLICT DO NOTHING
                RETURNING coin"""),
                {"day": day, "coin": coin, "side": side}).scalar()
            if inserted is None or previous == side:
                continue
            c.execute(text("""
                UPDATE trend_trial_alerts SET status = 'SUPERSEDED',
                       decided_at = now()
                WHERE coin = :coin AND status = 'PENDING'"""), {"coin": coin})
            raised.append(c.execute(text("""
                INSERT INTO trend_trial_alerts
                    (coin, target_side, previous_side, signal_day, status)
                VALUES (:coin, :side, :previous, :day, 'PENDING')
                RETURNING id"""), {"coin": coin, "side": side,
                                   "previous": previous, "day": day}).scalar())
    return raised


def latest_signals(c) -> dict[str, dict]:
    rows = c.execute(text("""
        SELECT DISTINCT ON (coin) coin, side, signal_day
        FROM trend_trial_signals ORDER BY coin, signal_day DESC""")).mappings()
    return {r["coin"]: {"side": r["side"],
                        "signal_day": r["signal_day"].isoformat()} for r in rows}


# --- owner enrolment ---------------------------------------------------------


def settings(c) -> dict | None:
    row = c.execute(text("""
        SELECT owner_id, account_address, paused, paused_reason, enrolled_at
        FROM trend_trial_settings WHERE id = 1""")).mappings().first()
    return dict(row) if row else None


def require_owner(c, owner_id: str) -> dict:
    current = settings(c)
    if current is None:
        raise Refused("not_enrolled")
    if current["owner_id"] != owner_id:
        raise Refused("not_the_trial_owner")
    return current


def enroll(engine, owner_id: str, account_address: str) -> dict:
    address = (account_address or "").strip().lower()
    if not ADDRESS.fullmatch(address):
        raise Refused("invalid_account_address")
    with engine.begin() as c:
        current = settings(c)
        if current and current["owner_id"] != owner_id:
            raise Refused("not_the_trial_owner")
        c.execute(text("""
            INSERT INTO trend_trial_settings (id, owner_id, account_address)
            VALUES (1, :owner, :address)
            ON CONFLICT (id) DO UPDATE SET account_address = EXCLUDED.account_address,
                updated_at = now()"""), {"owner": owner_id, "address": address})
        record_audit(c, action="TREND_TRIAL_ENROLLED", target=address,
                     before=current and {"account_address":
                                         current["account_address"]},
                     after={"account_address": address},
                     actor_type="user", actor_id=owner_id)
        return settings(c)


def set_paused(engine, owner_id: str, paused: bool, reason: str) -> dict:
    with engine.begin() as c:
        require_owner(c, owner_id)
        c.execute(text("""
            UPDATE trend_trial_settings SET paused = :p, paused_reason = :r,
                   updated_at = now() WHERE id = 1"""),
                  {"p": paused, "r": reason if paused else None})
        record_audit(c, action="TREND_TRIAL_PAUSED" if paused
                     else "TREND_TRIAL_RESUMED", target="trend_trial",
                     after={"reason": reason}, actor_type="user",
                     actor_id=owner_id)
        return settings(c)


def dismiss(engine, owner_id: str, alert_id: int) -> dict:
    with engine.begin() as c:
        require_owner(c, owner_id)
        row = c.execute(text("""
            UPDATE trend_trial_alerts SET status = 'DISMISSED', decided_at = now()
            WHERE id = :id AND status = 'PENDING' RETURNING id"""),
            {"id": alert_id}).scalar()
        if row is None:
            raise Refused("alert_not_pending")
        record_audit(c, action="TREND_TRIAL_ALERT_DISMISSED",
                     target=str(alert_id), after={}, actor_type="user",
                     actor_id=owner_id)
        return alert_view(c, alert_id)


# --- reading Hyperliquid -----------------------------------------------------


def read_market(info) -> dict[str, dict]:
    meta = info({"type": "meta"})
    mids = info({"type": "allMids"})
    universe = meta.get("universe") if isinstance(meta, dict) else None
    if not isinstance(universe, list) or not isinstance(mids, dict):
        raise Refused("market_unreadable")
    out = {}
    for index, asset in enumerate(universe):
        name = asset.get("name") if isinstance(asset, dict) else None
        if name in COINS:
            mid = exchange.dec(mids.get(name))
            if mid is None or mid <= 0:
                raise Refused("market_unreadable", {"coin": name})
            out[name] = {"spec": AssetSpec(index=index, name=name,
                                           sz_decimals=int(asset["szDecimals"])),
                         "mid": mid}
    if set(out) != set(COINS):
        raise Refused("market_unreadable")
    return out


def read_account(info, master: str) -> dict:
    state = info({"type": "clearinghouseState", "user": master})
    summary = state.get("marginSummary") if isinstance(state, dict) else None
    value = exchange.dec((summary or {}).get("accountValue"))
    entries = state.get("assetPositions") if isinstance(state, dict) else None
    if value is None or not isinstance(entries, list):
        raise Refused("account_unreadable")
    positions = {coin: Decimal(0) for coin in COINS}
    for entry in entries:
        position = entry.get("position") if isinstance(entry, dict) else None
        coin = (position or {}).get("coin")
        if coin in positions:
            size = exchange.dec(position.get("szi"))
            if size is None:
                raise Refused("account_unreadable")
            positions[coin] = size
    return {"account_value": value, "positions": positions}


def agent_approved(info, master: str, agent: str, now_ms: int) -> bool:
    agents = info({"type": "extraAgents", "user": master})
    if not isinstance(agents, list):
        raise Refused("agent_list_unreadable")
    for entry in agents:
        if not isinstance(entry, dict):
            continue
        if str(entry.get("address", "")).lower() == agent:
            valid = entry.get("validUntil")
            return valid is None or int(valid) > now_ms
    return False


# --- sending -----------------------------------------------------------------


def _record_order(c, *, alert_id, purpose, coin, is_buy, size, price, cloid):
    return c.execute(text("""
        INSERT INTO trend_trial_orders (alert_id, purpose, coin, is_buy, size,
                                        limit_price, cloid, status)
        VALUES (:alert, :purpose, :coin, :buy, :size, :price, :cloid, 'SENDING')
        RETURNING id"""), {"alert": alert_id, "purpose": purpose, "coin": coin,
                           "buy": is_buy, "size": size, "price": price,
                           "cloid": cloid}).scalar()


def _finish_order(c, order_id, outcome: dict) -> None:
    c.execute(text("""
        UPDATE trend_trial_orders SET status = :status, filled_size = :filled,
               avg_price = :avg, error = :error, updated_at = now()
        WHERE id = :id"""), {"id": order_id, "status": outcome["status"],
                             "filled": outcome.get("filled"),
                             "avg": outcome.get("avg_price"),
                             "error": outcome.get("error")})


def _send_signed(signer: TrendSigner, send, action: dict) -> object:
    nonce = _nonce(_now_ms())
    payload = {"action": action, "nonce": nonce,
               "signature": signer.sign(action, nonce), "vaultAddress": None}
    return send(payload)


def _order(engine, signer, send, *, alert_id, purpose, market, coin,
           is_buy: bool, size: Decimal, reduce_only: bool) -> dict:
    spec, mid = market[coin]["spec"], market[coin]["mid"]
    price = aggressive_limit_price(mid, is_buy=is_buy, slippage=SLIPPAGE,
                                   sz_decimals=spec.sz_decimals)
    cloid = "0x" + uuid.uuid4().hex
    order = build_order("FULL_CLOSE" if reduce_only else "OPEN", asset=spec,
                        is_buy=is_buy, size=size, limit_price=price,
                        cloid=cloid)
    if not reduce_only and order.size * price > MAX_NOTIONAL_USD:
        raise Refused("notional_above_cap", {"coin": coin})
    with engine.begin() as c:
        order_id = _record_order(c, alert_id=alert_id, purpose=purpose,
                                 coin=coin, is_buy=is_buy, size=order.size,
                                 price=price, cloid=cloid)
    try:
        outcome = exchange.classify_order(
            _send_signed(signer, send, order_action(order)))
    except exchange.ExchangeUnknown as exc:
        outcome = {"status": "UNKNOWN", "error": str(exc)}
    if outcome["status"] == "FILLED" and outcome["filled"] < order.size:
        outcome["status"] = "PARTIAL"
    with engine.begin() as c:
        _finish_order(c, order_id, outcome)
    return {"purpose": purpose, "coin": coin,
            "side": "BUY" if is_buy else "SELL", "size": str(order.size),
            "limit_price": str(price), "status": outcome["status"],
            "filled": None if outcome.get("filled") is None
            else str(outcome["filled"]),
            "avg_price": None if outcome.get("avg_price") is None
            else str(outcome["avg_price"]),
            "error": outcome.get("error")}


def _set_leverage(engine, signer, send, *, alert_id, market, coin) -> dict:
    action = {"type": "updateLeverage", "asset": market[coin]["spec"].index,
              "isCross": False, "leverage": LEVERAGE}
    with engine.begin() as c:
        order_id = _record_order(c, alert_id=alert_id, purpose="LEVERAGE",
                                 coin=coin, is_buy=None, size=None, price=None,
                                 cloid=None)
    try:
        outcome = exchange.classify_simple(_send_signed(signer, send, action))
    except exchange.ExchangeUnknown as exc:
        outcome = {"status": "UNKNOWN", "error": str(exc)}
    with engine.begin() as c:
        _finish_order(c, order_id, outcome)
    return {"purpose": "LEVERAGE", "coin": coin, "status": outcome["status"],
            "error": outcome.get("error")}


# --- the owner's actions -----------------------------------------------------


def _claim(engine) -> bool:
    with engine.begin() as c:
        return c.execute(text(f"""
            UPDATE trend_trial_settings
            SET busy_until = now() + interval '{BUSY_SECONDS} seconds'
            WHERE id = 1 AND (busy_until IS NULL OR busy_until < now())
            RETURNING id""")).scalar() is not None


def _release(engine) -> None:
    with engine.begin() as c:
        c.execute(text(
            "UPDATE trend_trial_settings SET busy_until = NULL WHERE id = 1"))


def _ready(environ, signer_loader):
    if not sending_enabled(environ):
        raise Refused("sending_disabled")
    signer = signer_loader(environ)
    if signer is None:
        raise Refused("agent_key_not_configured")
    return signer


def execute_alert(engine, owner_id: str, alert_id: int, *, info=None,
                  send=None, environ=None,
                  signer_loader: Callable = load_signer) -> dict:
    info = info or exchange.default_info("CURRENT_STATE_CONFIRMATION")
    send = send or exchange.default_send
    with engine.begin() as c:
        trial = require_owner(c, owner_id)
        alert = c.execute(text("""
            SELECT id, coin, target_side, status FROM trend_trial_alerts
            WHERE id = :id FOR UPDATE"""), {"id": alert_id}).mappings().first()
        if alert is None:
            raise Refused("alert_not_found")
        if alert["status"] != "PENDING":
            raise Refused("alert_not_pending", {"status": alert["status"]})
        if trial["paused"]:
            raise Refused("trial_paused", {"reason": trial["paused_reason"]})
    signer = _ready(environ, signer_loader)
    if not _claim(engine):
        raise Refused("another_action_in_progress")
    steps: list[dict] = []
    coin, target = alert["coin"], alert["target_side"]
    master = trial["account_address"]
    with engine.begin() as c:
        taken = c.execute(text("""
            UPDATE trend_trial_alerts SET status = 'EXECUTING'
            WHERE id = :id AND status = 'PENDING' RETURNING id"""),
            {"id": alert_id}).scalar()
    if taken is None:
        _release(engine)
        raise Refused("alert_not_pending")
    try:
        status, reason = _bring_to_side(
            engine, signer, send, info, master=master, alert_id=alert_id,
            coin=coin, target=target, steps=steps)
    except Refused as exc:
        status, reason = "FAILED", exc.reason
    except Exception as exc:  # noqa: BLE001 - recorded, never hidden
        status, reason = "FAILED", f"error:{type(exc).__name__}"
    finally:
        _release(engine)
    with engine.begin() as c:
        c.execute(text("""
            UPDATE trend_trial_alerts SET status = :status, decided_at = now(),
                   result = CAST(:result AS jsonb) WHERE id = :id"""),
                  {"id": alert_id, "status": status,
                   "result": json.dumps({"reason": reason, "steps": steps})})
        if reason == "stop_level_reached":
            c.execute(text("""
                UPDATE trend_trial_settings SET paused = true,
                       paused_reason = 'stop_level_reached' WHERE id = 1"""))
        record_audit(c, action="TREND_TRIAL_ALERT_EXECUTED", target=str(alert_id),
                     after={"status": status, "reason": reason, "steps": steps},
                     actor_type="user", actor_id=owner_id)
        return alert_view(c, alert_id)


def _bring_to_side(engine, signer, send, info, *, master, alert_id, coin,
                   target, steps) -> tuple[str, str]:
    if not agent_approved(info, master, signer.address, _now_ms()):
        raise Refused("agent_not_approved")
    market = read_market(info)
    account = read_account(info, master)
    held = account["positions"][coin]
    want_long = target == "LONG"
    if held != 0 and (held > 0) == want_long:
        return "EXECUTED", "already_in_position"
    if held != 0:
        step = _order(engine, signer, send, alert_id=alert_id, purpose="CLOSE",
                      market=market, coin=coin, is_buy=held < 0, size=abs(held),
                      reduce_only=True)
        steps.append(step)
        if step["status"] != "FILLED":
            return "FAILED", "close_not_filled"
        account = read_account(info, master)
    if account["account_value"] < STOP_EQUITY_USD:
        return "FAILED", "stop_level_reached"
    step = _set_leverage(engine, signer, send, alert_id=alert_id,
                         market=market, coin=coin)
    steps.append(step)
    if step["status"] != "OK":
        return "FAILED", "leverage_not_set"
    size = round_size(STAKE_USD / market[coin]["mid"],
                      market[coin]["spec"].sz_decimals)
    step = _order(engine, signer, send, alert_id=alert_id, purpose="OPEN",
                  market=market, coin=coin, is_buy=want_long, size=size,
                  reduce_only=False)
    steps.append(step)
    if step["status"] == "FILLED":
        return "EXECUTED", "position_opened"
    return "FAILED", "open_not_filled"


def close_all(engine, owner_id: str, *, info=None, send=None, environ=None,
              signer_loader: Callable = load_signer) -> dict:
    info = info or exchange.default_info("CURRENT_STATE_CONFIRMATION")
    send = send or exchange.default_send
    with engine.begin() as c:
        trial = require_owner(c, owner_id)
    signer = _ready(environ, signer_loader)
    if not _claim(engine):
        raise Refused("another_action_in_progress")
    steps = []
    try:
        market = read_market(info)
        account = read_account(info, trial["account_address"])
        for coin, held in account["positions"].items():
            if held != 0:
                steps.append(_order(engine, signer, send, alert_id=None,
                                    purpose="EMERGENCY_CLOSE", market=market,
                                    coin=coin, is_buy=held < 0, size=abs(held),
                                    reduce_only=True))
    finally:
        _release(engine)
        set_paused(engine, owner_id, True, "close_all")
    with engine.begin() as c:
        record_audit(c, action="TREND_TRIAL_CLOSE_ALL", target="trend_trial",
                     after={"steps": steps}, actor_type="user",
                     actor_id=owner_id)
    return {"steps": steps,
            "all_closed": all(s["status"] == "FILLED" for s in steps)}


def preflight(engine, owner_id: str, *, info=None, environ=None,
              signer_loader: Callable = load_signer) -> dict:
    """What a click would do now, signed but never sent."""
    info = info or exchange.default_info("CURRENT_STATE_CONFIRMATION")
    with engine.connect() as c:
        trial = require_owner(c, owner_id)
        signals = latest_signals(c)
    signer = signer_loader(environ)
    report: dict = {"sending_enabled": sending_enabled(environ),
                    "agent_key_configured": signer is not None,
                    "agent_address": signer.address if signer else None}
    master = trial["account_address"]
    report["agent_approved"] = (agent_approved(info, master, signer.address,
                                               _now_ms()) if signer else None)
    market = read_market(info)
    account = read_account(info, master)
    report["account_value"] = str(account["account_value"])
    report["stop_level"] = str(STOP_EQUITY_USD)
    plans = []
    for coin in COINS:
        target = (signals.get(coin) or {}).get("side")
        held = account["positions"][coin]
        size = round_size(STAKE_USD / market[coin]["mid"],
                          market[coin]["spec"].sz_decimals)
        price = aggressive_limit_price(
            market[coin]["mid"], is_buy=target == "LONG", slippage=SLIPPAGE,
            sz_decimals=market[coin]["spec"].sz_decimals)
        plan = {"coin": coin, "signal": target, "position": str(held),
                "mid": str(market[coin]["mid"]), "open_size": str(size),
                "open_limit_price": str(price),
                "open_notional": str((size * price).quantize(Decimal("0.01")))}
        if signer and target:
            order = build_order("OPEN", asset=market[coin]["spec"],
                                is_buy=target == "LONG", size=size,
                                limit_price=price, cloid="0x" + uuid.uuid4().hex)
            action, nonce = order_action(order), _nonce(_now_ms())
            plan["signature_checks"] = recover(
                action, nonce, signer.sign(action, nonce)) == signer.address
        plans.append(plan)
    report["plans"] = plans
    return report


# --- views -------------------------------------------------------------------


def _iso(value):
    return value.isoformat() if isinstance(value, datetime | date) else value


def alert_view(c, alert_id: int) -> dict:
    row = c.execute(text("""
        SELECT id, coin, target_side, previous_side, signal_day, status,
               created_at, decided_at, result
        FROM trend_trial_alerts WHERE id = :id"""), {"id": alert_id}).mappings().first()
    return {k: _iso(v) for k, v in dict(row).items()} if row else {}


def status(engine, owner_id: str, *, live: bool = False, info=None,
           environ=None, signer_loader: Callable = load_signer) -> dict:
    with engine.connect() as c:
        trial = require_owner(c, owner_id)
        alerts = [alert_view(c, i) for i in c.execute(text(
            "SELECT id FROM trend_trial_alerts ORDER BY id DESC LIMIT 20")).scalars()]
        orders = [{k: _iso(v) if not isinstance(v, Decimal) else str(v)
                   for k, v in dict(r).items()} for r in c.execute(text("""
            SELECT id, alert_id, purpose, coin, is_buy, size, limit_price,
                   status, filled_size, avg_price, error, created_at
            FROM trend_trial_orders ORDER BY id DESC LIMIT 20""")).mappings()]
        signals = latest_signals(c)
    signer = signer_loader(environ)
    view = {"mode": "REAL_MONEY_ON_CLICK",
            "coins": list(COINS), "stake_usd": str(STAKE_USD),
            "leverage": LEVERAGE, "margin": "isolated",
            "stop_level_usd": str(STOP_EQUITY_USD),
            "account_address": trial["account_address"],
            "paused": trial["paused"], "paused_reason": trial["paused_reason"],
            "sending_enabled": sending_enabled(environ),
            "agent_key_configured": signer is not None,
            "agent_address": signer.address if signer else None,
            "signals": signals,
            "pending_alerts": [a for a in alerts if a["status"] == "PENDING"],
            "alerts": alerts, "orders": orders,
            "can_withdraw": False}
    if live:
        info = info or exchange.default_info("MARKET_DATA")
        try:
            account = read_account(info, trial["account_address"])
            view["account"] = {"account_value": str(account["account_value"]),
                               "positions": {k: str(v) for k, v in
                                             account["positions"].items()}}
            if signer:
                view["agent_approved"] = agent_approved(
                    info, trial["account_address"], signer.address, _now_ms())
        except Exception as exc:  # noqa: BLE001 - live part is optional
            view["account"] = {"unavailable": type(exc).__name__}
    return view


def signal_day(now: datetime) -> date:
    from datetime import timedelta

    return (now.astimezone(UTC) - timedelta(minutes=10)).date()
