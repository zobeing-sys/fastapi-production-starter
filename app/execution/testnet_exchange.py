"""Testnet order submission (Prompt 4 batch 3, Sections 11 to 17).

One Execution Intent becomes one signed IOC order sent to the Hyperliquid
Testnet ``/exchange`` route, and nothing else. Submission is OFF by default
and needs every gate below to pass, checked in this order:

1. ``TESTNET_ORDER_SUBMISSION_ENABLED`` is exactly "true" on the backend;
2. TESTNET execution is enabled in ``execution_environments`` (operator
   action; the runtime role cannot change it, and MAINNET stays locked);
3. the order exists, may be submitted (PREPARED or CONFIRMED_NOT_EXECUTED)
   and matches the request (asset, client order id, reduce-only rule);
4. the account has an ACTIVE Agent Wallet whose last read-only verification
   was APPROVED, and its address is the signer's address;
5. the caller holds the account's financial worker lease and takes the
   intent's execution lock;
6. the clock gate allows the event type.

Only then is a nonce taken, the action signed and the order marked SUBMITTED
with its evidence (nonce, signer, action hash). The caller commits before the
network call, so a crash leaves a SUBMITTED order that is resolved, never
resent blindly. A transport error or an answer that cannot be read makes the
order ORDER_STATUS_UNKNOWN.

Its only caller is ``manual_orders`` (one operator-requested order at a
time, batch 4).
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from sqlalchemy import text

from app.execution import locks, orders
from app.execution.clock_gate import clock_gate_now
from app.execution.environment import (
    assert_testnet_url,
    require_execution_enabled,
    testnet_endpoint,
)
from app.execution.nonce import next_nonce
from app.execution.order_wire import TestnetOrder, order_action
from app.execution.testnet_signer import TestnetSigner
from app.services.audit_journal import record_audit

SUBMISSION_FLAG_ENV = "TESTNET_ORDER_SUBMISSION_ENABLED"
EXECUTION_LOCK_TTL = timedelta(seconds=60)
TIMEOUT_SECONDS = 10
MAX_RESPONSE_BYTES = 200_000
MAX_ERROR_TEXT = 300

Transport = Callable[[str, dict], object]


class SubmissionBlocked(RuntimeError):
    """A gate refused the submission; nothing was signed or sent."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class ExchangeTransportError(RuntimeError):
    """The request may or may not have reached the exchange."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason  # one of orders.UNKNOWN_REASONS


@dataclass(frozen=True)
class PreparedSubmission:
    cloid: str
    account_id: Any
    execution_intent_id: Any
    asset: str
    copy_relationship_id: Any
    requested_size: Decimal
    holder: str
    payload: dict[str, Any]


def submission_flag_enabled(environ=None) -> bool:
    env = os.environ if environ is None else environ
    return (env.get(SUBMISSION_FLAG_ENV) or "").strip() == "true"


def _order_row(connection, cloid: str):
    return connection.execute(
        text("""
            SELECT execution_intent_id, account_id, asset, event_type,
                   copy_relationship_id
            FROM execution_orders WHERE client_order_id = :c
        """),
        {"c": cloid},
    ).mappings().one_or_none()


def _agent_ready(connection, account_id, signer_address: str) -> bool:
    return connection.execute(
        text("""
            SELECT 1 FROM testnet_agent_wallets
            WHERE account_id = :account AND status = 'ACTIVE'
              AND last_verification = 'APPROVED'
              AND testnet_agent_address = :signer
        """),
        {"account": account_id, "signer": signer_address},
    ).scalar_one_or_none() is not None


def prepare_testnet_submission(connection, *, order: TestnetOrder,
                               signer: TestnetSigner, holder: str,
                               now: datetime, environ=None) -> PreparedSubmission:
    """Check every gate, sign, and mark the order SUBMITTED (not sent)."""
    if not submission_flag_enabled(environ):
        raise SubmissionBlocked("submission_flag_off")
    require_execution_enabled(connection, "TESTNET")
    orders.may_submit(connection, order.cloid)
    row = _order_row(connection, order.cloid)
    if row["asset"] != order.asset.name.upper():
        raise SubmissionBlocked("asset_mismatch")
    if order.reduce_only != (row["event_type"] in {"REDUCE", "FULL_CLOSE",
                                                   "RECOVERY_CLOSE"}):
        raise SubmissionBlocked("reduce_only_mismatch")
    if not _agent_ready(connection, row["account_id"], signer.address):
        raise SubmissionBlocked("agent_not_approved")
    if locks.lease_holder(connection, row["account_id"], now) != holder:
        raise SubmissionBlocked("worker_lease_not_held")
    if not locks.acquire_execution_lock(
            connection, execution_intent_id=row["execution_intent_id"],
            account_id=row["account_id"], asset=row["asset"],
            copy_relationship_id=row["copy_relationship_id"], holder=holder,
            now=now, ttl=EXECUTION_LOCK_TTL):
        raise SubmissionBlocked("execution_lock_busy")
    decision = clock_gate_now(connection, row["event_type"], now)
    if not decision.allowed:
        raise SubmissionBlocked(f"clock_{decision.reason}")

    nonce = next_nonce(connection, signer.address, int(now.timestamp() * 1000))
    action = order_action(order)
    signature, action_hash = signer.sign_testnet_action(action, nonce)
    connection.execute(
        text("""
            UPDATE execution_orders
            SET status = 'SUBMITTED', nonce = :nonce, signer_address = :signer,
                action_hash = :hash, submitted_at = :now, exchange_oid = NULL,
                exchange_detail = NULL, updated_at = :now
            WHERE client_order_id = :c
        """),
        {"nonce": nonce, "signer": signer.address, "hash": action_hash,
         "now": now, "c": order.cloid},
    )
    record_audit(connection, action="TESTNET_ORDER_SUBMITTED", target=order.cloid,
                 after={"environment": "TESTNET", "event_type": row["event_type"],
                        "asset": row["asset"], "nonce": nonce,
                        "action_hash": action_hash,
                        "reduce_only": order.reduce_only})
    return PreparedSubmission(
        cloid=order.cloid, account_id=row["account_id"],
        execution_intent_id=row["execution_intent_id"], asset=row["asset"],
        copy_relationship_id=row["copy_relationship_id"],
        requested_size=order.size, holder=holder,
        payload={"action": action, "nonce": nonce, "signature": signature,
                 "vaultAddress": None},
    )


def _urllib_transport(url: str, body: dict) -> object:
    request = Request(url, data=json.dumps(body).encode(),
                      headers={"Content-Type": "application/json"},
                      method="POST")
    try:
        with urlopen(request, timeout=TIMEOUT_SECONDS) as response:  # noqa: S310
            raw = response.read(MAX_RESPONSE_BYTES + 1)
    except TimeoutError as exc:
        raise ExchangeTransportError("TIMEOUT") from exc
    except ConnectionResetError as exc:
        raise ExchangeTransportError("CONNECTION_RESET") from exc
    except HTTPError as exc:
        raise ExchangeTransportError("UNCERTAIN_RESPONSE") from exc
    except (URLError, OSError) as exc:
        raise ExchangeTransportError("LOST_RESPONSE") from exc
    if len(raw) > MAX_RESPONSE_BYTES:
        raise ExchangeTransportError("UNCERTAIN_RESPONSE")
    try:
        return json.loads(raw)
    except ValueError as exc:
        raise ExchangeTransportError("UNCERTAIN_RESPONSE") from exc


def send_testnet_submission(prepared: PreparedSubmission, *,
                            transport: Transport | None = None) -> object:
    url = testnet_endpoint("exchange")
    assert_testnet_url(url)
    return (transport or _urllib_transport)(url, prepared.payload)


def _decimal(value: object) -> Decimal | None:
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return number if number.is_finite() else None


def classify_exchange_answer(answer: object,
                             requested_size: Decimal) -> tuple[str, dict]:
    """Map the exchange answer to an order status and a short detail.

    Returns ORDER_STATUS_UNKNOWN for anything that is not clearly one of the
    documented answers.
    """
    if not isinstance(answer, dict):
        return orders.ORDER_STATUS_UNKNOWN, {"reason": "answer_not_an_object"}
    if answer.get("status") == "err":
        message = str(answer.get("response", ""))[:MAX_ERROR_TEXT]
        return "REJECTED", {"reason": "action_rejected", "error": message}
    data = (answer.get("response") or {}) if answer.get("status") == "ok" else {}
    statuses = (data.get("data") or {}).get("statuses") if isinstance(
        data, dict) and data.get("type") == "order" else None
    if not isinstance(statuses, list) or len(statuses) != 1 or not isinstance(
            statuses[0], dict):
        return orders.ORDER_STATUS_UNKNOWN, {"reason": "answer_unrecognised"}
    entry = statuses[0]
    if "error" in entry:
        return "REJECTED", {"reason": "order_rejected",
                            "error": str(entry["error"])[:MAX_ERROR_TEXT]}
    if "filled" in entry and isinstance(entry["filled"], dict):
        filled = entry["filled"]
        total = _decimal(filled.get("totalSz"))
        oid = filled.get("oid")
        if total is None or not isinstance(oid, int):
            return orders.ORDER_STATUS_UNKNOWN, {"reason": "fill_unreadable"}
        status = "FILLED" if total == requested_size else "PARTIALLY_FILLED"
        avg_price = _decimal(filled.get("avgPx"))
        return status, {"reason": "exchange_reported", "oid": oid,
                        "total_size": str(total),
                        "avg_price": None if avg_price is None else str(avg_price)}
    if "resting" in entry and isinstance(entry["resting"], dict):
        oid = entry["resting"].get("oid")
        if not isinstance(oid, int):
            return orders.ORDER_STATUS_UNKNOWN, {"reason": "resting_unreadable"}
        return "RESTING", {"reason": "exchange_reported", "oid": oid}
    return orders.ORDER_STATUS_UNKNOWN, {"reason": "answer_unrecognised"}


def record_testnet_outcome(connection, prepared: PreparedSubmission, *,
                           answer: object = None,
                           transport_error: ExchangeTransportError | None = None,
                           now: datetime) -> str:
    """Store the result of one send and release the execution lock."""
    if transport_error is not None:
        orders.mark_unknown(connection, prepared.cloid, transport_error.reason, now)
        status = orders.ORDER_STATUS_UNKNOWN
    else:
        status, detail = classify_exchange_answer(answer, prepared.requested_size)
        if status == orders.ORDER_STATUS_UNKNOWN:
            orders.mark_unknown(connection, prepared.cloid, "UNCERTAIN_RESPONSE",
                                now)
        else:
            connection.execute(
                text("""
                    UPDATE execution_orders
                    SET status = :status, exchange_oid = :oid,
                        exchange_detail = CAST(:detail AS jsonb), updated_at = :now
                    WHERE client_order_id = :c AND status = 'SUBMITTED'
                """),
                {"status": status, "oid": detail.get("oid"),
                 "detail": json.dumps(detail), "now": now, "c": prepared.cloid},
            )
            record_audit(connection, action="TESTNET_ORDER_RESULT",
                         target=prepared.cloid,
                         after={"environment": "TESTNET", "status": status,
                                **detail})
    locks.release_execution_lock(
        connection, execution_intent_id=prepared.execution_intent_id,
        account_id=prepared.account_id, asset=prepared.asset,
        copy_relationship_id=prepared.copy_relationship_id,
        holder=prepared.holder)
    return status


def submit_testnet_order(engine, *, order: TestnetOrder, signer: TestnetSigner,
                         holder: str, clock: Callable[[], datetime],
                         transport: Transport | None = None,
                         environ=None) -> str:
    """Gate, sign and commit; send; then record the outcome. Returns the status."""
    with engine.begin() as connection:
        prepared = prepare_testnet_submission(
            connection, order=order, signer=signer, holder=holder, now=clock(),
            environ=environ)
    answer, failure = None, None
    try:
        answer = send_testnet_submission(prepared, transport=transport)
    except ExchangeTransportError as exc:
        failure = exc
    with engine.begin() as connection:
        return record_testnet_outcome(connection, prepared, answer=answer,
                                      transport_error=failure, now=clock())


# --- leverage (lot 5b) ------------------------------------------------------


def set_testnet_leverage(engine, *, account_id, asset_index: int, asset: str,
                         setting, signer: TestnetSigner, holder: str,
                         clock: Callable[[], datetime],
                         transport: Transport | None = None,
                         environ=None) -> None:
    """Sign and send one ``updateLeverage`` action, under the order gates.

    Same gates as an order: the submission flag, TESTNET execution enabled,
    an approved agent that is the signer, the caller's worker lease and the
    clock gate for an entry. Raises SubmissionBlocked when a gate refuses or
    the exchange refuses the change, ExchangeTransportError when the answer
    is lost (the setting is then unknown and the entry must not follow).
    """
    from app.execution.leverage import update_leverage_action

    now = clock()
    with engine.begin() as connection:
        if not submission_flag_enabled(environ):
            raise SubmissionBlocked("submission_flag_off")
        require_execution_enabled(connection, "TESTNET")
        if not _agent_ready(connection, account_id, signer.address):
            raise SubmissionBlocked("agent_not_approved")
        if locks.lease_holder(connection, account_id, now) != holder:
            raise SubmissionBlocked("worker_lease_not_held")
        decision = clock_gate_now(connection, "OPEN", now)
        if not decision.allowed:
            raise SubmissionBlocked(f"clock_{decision.reason}")
        nonce = next_nonce(connection, signer.address, int(now.timestamp() * 1000))
        action = update_leverage_action(asset_index, setting)
        signature, action_hash = signer.sign_testnet_action(action, nonce)
        record_audit(connection, action="TESTNET_LEVERAGE_SUBMITTED",
                     target=f"testnet_account:{account_id}",
                     after={"environment": "TESTNET", "asset": asset.upper(),
                            **setting.describe(), "nonce": nonce,
                            "action_hash": action_hash})
    url = testnet_endpoint("exchange")
    assert_testnet_url(url)
    answer = (transport or _urllib_transport)(
        url, {"action": action, "nonce": nonce, "signature": signature,
              "vaultAddress": None})
    accepted = isinstance(answer, dict) and answer.get("status") == "ok"
    with engine.begin() as connection:
        record_audit(connection, action="TESTNET_LEVERAGE_RESULT",
                     target=f"testnet_account:{account_id}",
                     after={"environment": "TESTNET", "asset": asset.upper(),
                            **setting.describe(), "accepted": accepted,
                            "error": None if accepted else str(
                                answer.get("response", "") if isinstance(
                                    answer, dict) else "answer_not_an_object"
                            )[:MAX_ERROR_TEXT]})
    if not accepted:
        raise SubmissionBlocked("leverage_update_refused")
