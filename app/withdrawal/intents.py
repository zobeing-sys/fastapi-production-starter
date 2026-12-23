"""Withdrawal Intents, Capital Holds and provider events (Prompt 6).

Three separate actions (Section 3): opening the screen moves nothing;
``prepare`` stores an intent and a preview; only ``confirm`` authorizes, and
even then this foundation stops at CAPITAL_HELD: there is no submission code.
A transfer can be added later only for a route that is PRODUCTION_VALIDATED,
to a VERIFIED owner beneficiary, and after Prompt 5's audit.

Invariants enforced here and in the database:

- one Withdrawal Intent, at most one live Capital Hold (partial unique index);
- a repeated confirm returns the same intent and creates nothing (43);
- confirm revalidates the live state first; a changed Safe Withdrawable
  expires the preview and asks for a fresh review (14);
- unresolved balance-affecting state gives REQUIRES_REVIEW (15);
- a provider event is applied at most once, and never moves a terminal
  state (46).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import text

from app.services.audit_journal import record_audit
from app.withdrawal import states
from app.withdrawal.safe_amount import READY, SafeWithdrawable

# Section 19: V1 settles in USDC only, over a validated route.
SETTLEMENT_ASSET_ALLOWLIST = frozenset({"USDC"})


class WithdrawalRefused(RuntimeError):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class Preparation:
    user_id: str
    source_account: str
    beneficiary_id: UUID
    route_id: UUID | None
    amount: Decimal
    settlement_asset: str
    source_network: str
    estimated_fees: Decimal


def _lock(connection, withdrawal_id: UUID) -> dict:
    row = connection.execute(text("""
        SELECT * FROM withdrawals WHERE fomocopy_withdrawal_id = :w FOR UPDATE
    """), {"w": withdrawal_id}).mappings().one_or_none()
    if row is None:
        raise LookupError("Unknown withdrawal")
    return dict(row)


def _event(connection, withdrawal_id: UUID, old: str | None, new: str,
           actor: str, detail: dict | None = None) -> None:
    connection.execute(text("""
        INSERT INTO withdrawal_events
            (fomocopy_withdrawal_id, from_status, to_status, actor, detail)
        VALUES (:w, :old, :new, :actor, CAST(:d AS jsonb))
    """), {"w": withdrawal_id, "old": old, "new": new, "actor": actor,
           "d": json.dumps(detail or {}, default=str)})
    record_audit(connection, action=f"WITHDRAWAL_{new}",
                 target=f"withdrawal:{withdrawal_id}",
                 before={"status": old}, after={"status": new, **(detail or {})})


def _move(connection, row: dict, new: str, actor: str,
          detail: dict | None = None, **stamps: Any) -> None:
    states.check_transition(row["status"], new)
    sets = ", ".join(f"{k} = :{k}" for k in stamps)
    connection.execute(text(f"""
        UPDATE withdrawals SET status = :new, updated_at = now()
            {', ' + sets if sets else ''}
        WHERE fomocopy_withdrawal_id = :w
    """), {"new": new, "w": row["fomocopy_withdrawal_id"], **stamps})
    _event(connection, row["fomocopy_withdrawal_id"], row["status"], new, actor,
           detail)
    row["status"] = new


def _beneficiary(connection, beneficiary_id: UUID, user_id: str) -> dict:
    row = connection.execute(text("""
        SELECT * FROM beneficiaries
        WHERE beneficiary_id = :b AND owner_id = :u
    """), {"b": beneficiary_id, "u": user_id}).mappings().one_or_none()
    if row is None:
        raise WithdrawalRefused("beneficiary_not_owned")
    return dict(row)


def prepare(connection, request: Preparation, safe: SafeWithdrawable, *,
            actor: str) -> dict:
    """Store an intent awaiting confirmation. Moves nothing."""
    if request.settlement_asset not in SETTLEMENT_ASSET_ALLOWLIST:
        raise WithdrawalRefused("settlement_asset_not_allowed")
    if request.amount <= 0:
        raise WithdrawalRefused("amount_not_positive")
    beneficiary = _beneficiary(connection, request.beneficiary_id,
                               request.user_id)
    status = "AWAITING_USER_CONFIRMATION"
    if safe.status != READY:
        status = "REQUIRES_REVIEW"
    elif request.amount + request.estimated_fees > safe.amount:
        raise WithdrawalRefused("request_exceeds_safe_withdrawable_amount")
    withdrawal_id = connection.execute(text("""
        INSERT INTO withdrawals
            (user_id, source_account, route_id, source_asset, source_network,
             crypto_amount, destination_type, beneficiary_id, network_fee,
             safe_withdrawable_snapshot, status)
        VALUES (:u, :src, :route, :asset, :net, :amount, :dest, :b, :fees,
                CAST(:safe AS jsonb), 'REQUESTED')
        RETURNING fomocopy_withdrawal_id
    """), {"u": request.user_id, "src": request.source_account,
           "route": request.route_id, "asset": request.settlement_asset,
           "net": request.source_network, "amount": request.amount,
           "dest": beneficiary["destination_type"],
           "b": request.beneficiary_id, "fees": request.estimated_fees,
           "safe": json.dumps({"status": safe.status, "amount": str(safe.amount),
                               "reasons": list(safe.reasons),
                               **safe.breakdown})}).scalar_one()
    _event(connection, withdrawal_id, None, "REQUESTED", actor)
    row = _lock(connection, withdrawal_id)
    _move(connection, row, status, actor,
          {"reasons": list(safe.reasons)} if safe.reasons else None)
    return row


def _route_ready(connection, row: dict, beneficiary: dict) -> str | None:
    if beneficiary["state"] != "VERIFIED":
        return "beneficiary_not_verified"
    if row["route_id"] is None:
        return "route_not_validated"
    route = connection.execute(text("""
        SELECT r.state, r.destination_type, r.settlement_asset,
               p.state AS provider_state
        FROM provider_routes r
        LEFT JOIN offramp_providers p ON p.provider = r.provider
        WHERE r.route_id = :r
    """), {"r": row["route_id"]}).mappings().one_or_none()
    if route is None or route["state"] != "PRODUCTION_VALIDATED":
        return "route_not_validated"
    if route["destination_type"] != beneficiary["destination_type"] or \
            route["settlement_asset"] != row["source_asset"]:
        return "route_does_not_match_destination"
    if route["destination_type"] != "OWNER_WALLET" and \
            route["provider_state"] != "APPROVED":
        return "provider_not_approved"
    return None


def confirm(connection, withdrawal_id: UUID, *,
            revalidate: Callable[[], SafeWithdrawable], actor: str) -> dict:
    """The user's explicit authorization. Idempotent; creates one hold.

    ``revalidate`` reads the live account state again (Section 14). This
    foundation then stops at CAPITAL_HELD: no transfer exists.
    """
    row = _lock(connection, withdrawal_id)
    if row["status"] not in ("AWAITING_USER_CONFIRMATION",):
        return row  # a repeated tap: same state, nothing new (Section 43)
    beneficiary = _beneficiary(connection, row["beneficiary_id"], row["user_id"])
    blocked = _route_ready(connection, row, beneficiary)
    if blocked:
        raise WithdrawalRefused(blocked)
    safe = revalidate()
    if safe.status != READY:
        _move(connection, row, "REQUIRES_REVIEW", actor,
              {"reasons": list(safe.reasons)})
        return row
    previous = Decimal(row["safe_withdrawable_snapshot"]["amount"])
    need = row["crypto_amount"] + (row["network_fee"] or 0)
    if safe.amount != previous:
        if need > safe.amount:
            _move(connection, row, "REQUIRES_REVIEW", actor,
                  {"reason": "safe_withdrawable_changed",
                   "previous": str(previous), "current": str(safe.amount)})
            return row
        connection.execute(text("""
            UPDATE withdrawals SET safe_withdrawable_snapshot =
                CAST(:s AS jsonb) WHERE fomocopy_withdrawal_id = :w
        """), {"w": withdrawal_id, "s": json.dumps(
            {"status": safe.status, "amount": str(safe.amount), **safe.breakdown})})
        raise WithdrawalRefused("preview_expired_review_again")
    _move(connection, row, "AUTHORIZED", actor, authorized_at=_now(connection),
          confirmed_at=_now(connection))
    connection.execute(text("""
        INSERT INTO withdrawal_capital_holds
            (fomocopy_withdrawal_id, amount, estimated_fees, state)
        VALUES (:w, :a, :f, 'ACTIVE')
    """), {"w": withdrawal_id, "a": row["crypto_amount"],
           "f": row["network_fee"] or 0})
    _move(connection, row, "CAPITAL_HELD", actor)
    return row


def cancel(connection, withdrawal_id: UUID, *, actor: str) -> dict:
    row = _lock(connection, withdrawal_id)
    if row["status"] == "CANCELED":
        return row
    if row["status"] not in states.CANCELABLE:
        raise WithdrawalRefused("cannot_cancel_after_money_moved")
    connection.execute(text("""
        UPDATE withdrawal_capital_holds SET state = 'RELEASED', resolved_at = now()
        WHERE fomocopy_withdrawal_id = :w AND state IN ('CREATED','ACTIVE')
    """), {"w": withdrawal_id})
    _move(connection, row, "CANCELED", actor)
    return row


def active_hold_total(connection, user_id: str) -> Decimal:
    return connection.execute(text("""
        SELECT COALESCE(sum(h.amount + h.estimated_fees), 0)
        FROM withdrawal_capital_holds h
        JOIN withdrawals w ON w.fomocopy_withdrawal_id = h.fomocopy_withdrawal_id
        WHERE w.user_id = :u AND h.state IN ('CREATED','ACTIVE')
    """), {"u": user_id}).scalar_one()


def record_provider_event(connection, *, provider: str, provider_event_id: str,
                          withdrawal_id: UUID | None, provider_status: str | None,
                          mapped_status: str | None, authenticated: bool,
                          payload_hash: str) -> str:
    """Store one provider event; apply it at most once (Section 46).

    Returns the effect: ``duplicate``, ``unauthenticated`` (stored, never
    applied), ``ignored`` (would move a terminal or later state back), or
    ``applied``.
    """
    inserted = connection.execute(text("""
        INSERT INTO provider_webhook_events
            (provider, provider_event_id, fomocopy_withdrawal_id,
             provider_status, authenticated, payload_hash)
        VALUES (:p, :e, :w, :s, :auth, :h)
        ON CONFLICT (provider, provider_event_id) DO NOTHING
        RETURNING webhook_event_id
    """), {"p": provider, "e": provider_event_id, "w": withdrawal_id,
           "s": provider_status, "auth": authenticated,
           "h": payload_hash}).scalar_one_or_none()
    if inserted is None:
        return "duplicate"
    effect = "unauthenticated" if not authenticated else "ignored"
    if authenticated and withdrawal_id is not None and mapped_status:
        row = _lock(connection, withdrawal_id)
        if states.can_transition(row["status"], mapped_status):
            stamps = {"completed_at": _now(connection)} \
                if mapped_status == "COMPLETED" else {}
            _move(connection, row, mapped_status, f"provider:{provider}",
                  {"provider_event_id": provider_event_id}, **stamps)
            effect = "applied"
    connection.execute(text("""
        UPDATE provider_webhook_events SET state_effect = :e
        WHERE webhook_event_id = :id
    """), {"e": effect, "id": inserted})
    return effect


def _now(connection):
    return connection.execute(text("SELECT now()")).scalar_one()
