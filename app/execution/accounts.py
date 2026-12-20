"""Testnet account identity and Agent Wallet lifecycle (Sections 7, 8, 10).

The master (or subaccount) address is the account identity used for reads.
The Agent Wallet address only signs; it is stored separately and can never be
an account address (database trigger). An agent address is registered once
and never reused after DEREGISTERED, EXPIRED or PRUNED (unique column).
Only public addresses are stored; no private material ever reaches the
database or the logs.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import text

from app.services.audit_journal import record_audit

_ADDRESS = re.compile(r"^0x[0-9a-f]{40}$")
RETIRED = frozenset({"DEREGISTERED", "EXPIRED", "PRUNED"})
TRANSITIONS = {
    "PENDING": {"ACTIVE"} | RETIRED,
    "ACTIVE": RETIRED,
}


class AgentLifecycleError(RuntimeError):
    pass


def _address(value: str) -> str:
    address = (value or "").lower()
    if not _ADDRESS.fullmatch(address):
        raise ValueError("Invalid public address")
    return address


def register_testnet_account(connection, *, owner_id: str,
                             master_address: str) -> UUID:
    master = _address(master_address)
    account_id = connection.execute(
        text("""
            INSERT INTO testnet_accounts (owner_id, testnet_master_address)
            VALUES (:owner, :master)
            ON CONFLICT (testnet_master_address) DO NOTHING
            RETURNING account_id
        """),
        {"owner": owner_id, "master": master},
    ).scalar_one_or_none()
    if account_id is None:
        raise AgentLifecycleError("Testnet master address already registered")
    record_audit(connection, action="TESTNET_ACCOUNT_REGISTERED",
                 target=str(account_id),
                 after={"environment": "TESTNET", "master_suffix": master[-6:]})
    return account_id


def register_agent_wallet(connection, *, account_id: UUID,
                          agent_address: str) -> UUID:
    agent = _address(agent_address)
    reused = connection.execute(
        text("SELECT status FROM testnet_agent_wallets "
             "WHERE testnet_agent_address = :a"),
        {"a": agent},
    ).scalar_one_or_none()
    if reused is not None:
        raise AgentLifecycleError(
            f"Agent address already used (status {reused}); use a new Agent Wallet"
        )
    agent_wallet_id = connection.execute(
        text("""
            INSERT INTO testnet_agent_wallets (account_id, testnet_agent_address)
            VALUES (:account, :agent)
            RETURNING agent_wallet_id
        """),
        {"account": account_id, "agent": agent},
    ).scalar_one()
    record_audit(connection, action="TESTNET_AGENT_WALLET_REGISTERED",
                 target=str(agent_wallet_id),
                 after={"environment": "TESTNET", "agent_suffix": agent[-6:],
                        "status": "PENDING"})
    return agent_wallet_id


def set_agent_status(connection, *, agent_wallet_id: UUID, status: str,
                     now: datetime) -> None:
    current = connection.execute(
        text("SELECT status FROM testnet_agent_wallets "
             "WHERE agent_wallet_id = :id FOR UPDATE"),
        {"id": agent_wallet_id},
    ).scalar_one_or_none()
    if current is None:
        raise AgentLifecycleError("Unknown agent wallet")
    if status not in TRANSITIONS.get(current, set()):
        raise AgentLifecycleError(f"Transition {current} -> {status} is not allowed")
    connection.execute(
        text("""
            UPDATE testnet_agent_wallets
            SET status = :status, updated_at = :now,
                registered_at = CASE WHEN :status = 'ACTIVE' THEN :now
                                     ELSE registered_at END,
                retired_at = CASE WHEN :status IN
                                       ('DEREGISTERED', 'EXPIRED', 'PRUNED')
                                  THEN :now ELSE retired_at END
            WHERE agent_wallet_id = :id
        """),
        {"status": status, "now": now, "id": agent_wallet_id},
    )
    record_audit(connection, action="TESTNET_AGENT_WALLET_STATUS",
                 target=str(agent_wallet_id),
                 after={"environment": "TESTNET", "from": current, "to": status})


# Verification result -> lifecycle move (Section 10). UNVERIFIED never moves
# anything: a lost response is not evidence of approval or of removal.
_VERIFICATION_MOVES = {
    ("PENDING", "APPROVED"): "ACTIVE",
    ("ACTIVE", "EXPIRED"): "EXPIRED",
    ("ACTIVE", "NOT_LISTED"): "DEREGISTERED",
    ("ACTIVE", "WRONG_MASTER"): "DEREGISTERED",
    ("ACTIVE", "NOT_AN_AGENT"): "DEREGISTERED",
    ("PENDING", "EXPIRED"): "EXPIRED",
}


def apply_agent_verification(connection, *, agent_wallet_id: UUID, approval,
                             now: datetime) -> str:
    """Record one read-only Testnet verification and apply its lifecycle move.

    Returns the agent status after the call.
    """
    current = connection.execute(
        text("SELECT status FROM testnet_agent_wallets "
             "WHERE agent_wallet_id = :id FOR UPDATE"),
        {"id": agent_wallet_id},
    ).scalar_one_or_none()
    if current is None:
        raise AgentLifecycleError("Unknown agent wallet")
    valid_until = (
        datetime.fromtimestamp(approval.valid_until_ms / 1000, tz=UTC)
        if approval.valid_until_ms is not None else None
    )
    connection.execute(
        text("""
            UPDATE testnet_agent_wallets
            SET last_verified_at = :now, last_verification = :v,
                exchange_valid_until = :until, updated_at = :now
            WHERE agent_wallet_id = :id
        """),
        {"now": now, "v": approval.verification, "until": valid_until,
         "id": agent_wallet_id},
    )
    record_audit(connection, action="TESTNET_AGENT_WALLET_VERIFIED",
                 target=str(agent_wallet_id),
                 after={"environment": "TESTNET", "status": current,
                        "verification": approval.verification,
                        "reason": approval.reason})
    target = _VERIFICATION_MOVES.get((current, approval.verification))
    if target is None:
        return current
    set_agent_status(connection, agent_wallet_id=agent_wallet_id,
                     status=target, now=now)
    return target


def list_testnet_accounts(connection) -> list[dict]:
    rows = connection.execute(text("""
        SELECT a.account_id, a.owner_id, a.testnet_master_address,
               w.agent_wallet_id, w.testnet_agent_address, w.status,
               w.last_verified_at, w.last_verification, w.exchange_valid_until
        FROM testnet_accounts a
        LEFT JOIN testnet_agent_wallets w ON w.account_id = a.account_id
        ORDER BY a.created_at, w.created_at
    """)).mappings().all()
    return [dict(r) for r in rows]
