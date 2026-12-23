"""The owner's withdrawal wallet (Prompt 6 Sections 22 and 38).

Registering a wallet moves no money. A wallet is created UNVERIFIED and
becomes VERIFIED only when both are true:

- the receipt of a test deposit, read on Arbitrum One, shows a successful
  transfer of native USDC to exactly this address;
- the owner confirms the deposit was credited to their own account.

A live wallet is never replaced silently: a different address is refused
unless the owner, in a signed request, asks to replace it; the old one is
then DISABLED and the new one starts UNVERIFIED. Every change is audited.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID

from eth_utils import is_checksum_address, is_hex_address
from sqlalchemy import text

from app.services.audit_journal import record_audit
from app.withdrawal import arbitrum_rpc

NETWORK = "arbitrum"
ARBITRUM_USDC = "0xaf88d065e77c8cc2239327c5edb3a432268e5831"
USDC_DECIMALS = Decimal(10) ** 6
# keccak256("Transfer(address,address,uint256)")
TRANSFER_TOPIC = (
    "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef")
TX_HASH = re.compile(r"^0x[0-9a-f]{64}$")
ZERO_ADDRESS = "0x" + "0" * 40
CUSTODY = frozenset({"SELF_CUSTODY", "EXCHANGE_ACCOUNT"})


class DestinationRefused(ValueError):
    """The destination cannot be registered, verified or changed."""

    def __init__(self, reason: str, *, conflict: bool = False):
        super().__init__(reason)
        self.reason = reason
        self.conflict = conflict


def normalize_address(address: str) -> str:
    """A public EVM address, lowercased. Mixed case must be a valid checksum,
    so a mistyped character is caught instead of stored."""
    address = (address or "").strip()
    if not is_hex_address(address) or not address.startswith("0x"):
        raise DestinationRefused("not_a_public_address")
    body = address[2:]
    if body not in (body.lower(), body.upper()) and \
            not is_checksum_address(address):
        raise DestinationRefused("address_checksum_mismatch")
    address = address.lower()
    if address == ZERO_ADDRESS:
        raise DestinationRefused("not_a_public_address")
    return address


def mask(address: str) -> str:
    return f"{address[:6]}…{address[-4:]}"


def view(row) -> dict:
    return {
        "beneficiary_id": str(row["beneficiary_id"]),
        "destination_type": row["destination_type"],
        "network": row["network"],
        "masked_destination": row["masked_destination"],
        "custody": row["custody"],
        "label": row["label"],
        "state": row["state"],
        "verified_at": (row["verified_at"].isoformat()
                        if row["verified_at"] else None),
        "created_at": row["created_at"].isoformat(),
    }


def owner_wallets(connection, owner_id: str) -> list[dict]:
    rows = connection.execute(text("""
        SELECT * FROM beneficiaries
        WHERE owner_id = :o AND destination_type = 'OWNER_WALLET'
        ORDER BY created_at DESC
    """), {"o": owner_id}).mappings().all()
    return [view(r) for r in rows]


def _live(connection, owner_id: str):
    return connection.execute(text("""
        SELECT * FROM beneficiaries
        WHERE owner_id = :o AND destination_type = 'OWNER_WALLET'
          AND network = :n AND state <> 'DISABLED'
        FOR UPDATE
    """), {"o": owner_id, "n": NETWORK}).mappings().one_or_none()


def _audit(connection, action: str, owner_id: str, row, **extra) -> None:
    record_audit(connection, action=action, target=f"owner:{owner_id}",
                 actor_type="user", actor_id=owner_id,
                 after={"beneficiary_id": str(row["beneficiary_id"]),
                        "masked_destination": row["masked_destination"],
                        "network": row["network"], "state": row["state"],
                        **extra})


@dataclass(frozen=True)
class Registration:
    owner_id: str
    address: str
    custody: str
    label: str | None
    confirm_last4: str
    replace_existing: bool = False


def register(connection, request: Registration) -> tuple[dict, bool]:
    """Returns (wallet, created). The same address again changes nothing."""
    if request.custody not in CUSTODY:
        raise DestinationRefused("unknown_custody")
    address = normalize_address(request.address)
    if request.confirm_last4.strip().lower() != address[-4:]:
        raise DestinationRefused("confirmation_does_not_match_address")
    live = _live(connection, request.owner_id)
    if live is not None and live["destination_reference"] == address:
        return view(live), False
    if live is not None:
        if not request.replace_existing:
            raise DestinationRefused("another_wallet_is_registered",
                                     conflict=True)
        pending = connection.execute(text("""
            SELECT count(*) FROM withdrawals
            WHERE beneficiary_id = :b
              AND status NOT IN ('COMPLETED', 'CANCELED', 'REFUNDED')
        """), {"b": live["beneficiary_id"]}).scalar_one()
        if pending:
            raise DestinationRefused("wallet_has_open_withdrawals",
                                     conflict=True)
        old = connection.execute(text("""
            UPDATE beneficiaries SET state = 'DISABLED', verified_at = NULL
            WHERE beneficiary_id = :b RETURNING *
        """), {"b": live["beneficiary_id"]}).mappings().one()
        _audit(connection, "OWNER_WALLET_DISABLED", request.owner_id, old,
               reason="replaced_by_owner")
    row = connection.execute(text("""
        INSERT INTO beneficiaries (owner_id, destination_type, network,
            destination_reference, masked_destination, custody, label)
        VALUES (:o, 'OWNER_WALLET', :n, :a, :m, :c, :l)
        RETURNING *
    """), {"o": request.owner_id, "n": NETWORK, "a": address,
           "m": mask(address), "c": request.custody,
           "l": (request.label or None)}).mappings().one()
    _audit(connection, "OWNER_WALLET_REGISTERED", request.owner_id, row,
           custody=request.custody)
    return view(row), True


def _owned(connection, owner_id: str, beneficiary_id: UUID):
    row = connection.execute(text("""
        SELECT * FROM beneficiaries
        WHERE beneficiary_id = :b AND owner_id = :o
          AND destination_type = 'OWNER_WALLET'
        FOR UPDATE
    """), {"b": beneficiary_id, "o": owner_id}).mappings().one_or_none()
    if row is None:
        raise DestinationRefused("wallet_not_found")
    return row


def usdc_received(receipt: dict | None, address: str) -> Decimal:
    """Native USDC this receipt sent to ``address``; refuses anything else."""
    if not receipt:
        raise DestinationRefused("transaction_not_found")
    if str(receipt.get("status")) != "0x1":
        raise DestinationRefused("transaction_failed")
    total = Decimal(0)
    for log in receipt.get("logs") or []:
        topics = [str(t).lower() for t in log.get("topics") or []]
        if (str(log.get("address", "")).lower() == ARBITRUM_USDC
                and len(topics) == 3 and topics[0] == TRANSFER_TOPIC
                and topics[2][-40:] == address[2:]):
            total += Decimal(int(str(log.get("data")), 16)) / USDC_DECIMALS
    if total <= 0:
        raise DestinationRefused("no_usdc_sent_to_this_wallet")
    return total


def verify(connection, owner_id: str, beneficiary_id: UUID, *, tx_hash: str,
           received_confirmed: bool, rpc) -> dict:
    tx_hash = (tx_hash or "").strip().lower()
    if not TX_HASH.match(tx_hash):
        raise DestinationRefused("not_a_transaction_hash")
    if not received_confirmed:
        raise DestinationRefused("owner_must_confirm_receipt")
    row = _owned(connection, owner_id, beneficiary_id)
    if row["state"] == "VERIFIED":
        return view(row)
    if row["state"] == "DISABLED":
        raise DestinationRefused("wallet_disabled", conflict=True)
    used = connection.execute(text("""
        SELECT 1 FROM beneficiaries
        WHERE verification_evidence ->> 'tx_hash' = :t
    """), {"t": tx_hash}).first()
    if used:
        raise DestinationRefused("transaction_already_used", conflict=True)
    try:
        if arbitrum_rpc.chain_id(rpc) != arbitrum_rpc.CHAIN_ID:
            raise DestinationRefused("rpc_is_not_arbitrum_one")
        amount = usdc_received(arbitrum_rpc.receipt(rpc, tx_hash),
                               row["destination_reference"])
    except arbitrum_rpc.ArbitrumRpcError as exc:
        raise DestinationRefused("arbitrum_unreachable") from exc
    evidence = {"method": "arbitrum_receipt_and_owner_confirmation",
                "tx_hash": tx_hash, "asset": "USDC",
                "token": ARBITRUM_USDC, "amount": str(amount),
                "owner_confirmed_credit": True}
    verified = connection.execute(text("""
        UPDATE beneficiaries
        SET state = 'VERIFIED', verified_at = now(),
            verification_evidence = CAST(:e AS jsonb)
        WHERE beneficiary_id = :b RETURNING *
    """), {"b": beneficiary_id, "e": json.dumps(evidence)}).mappings().one()
    _audit(connection, "OWNER_WALLET_VERIFIED", owner_id, verified,
           tx_hash=tx_hash, amount=str(amount))
    return view(verified)


def disable(connection, owner_id: str, beneficiary_id: UUID) -> dict:
    row = _owned(connection, owner_id, beneficiary_id)
    if row["state"] == "DISABLED":
        return view(row)
    pending = connection.execute(text("""
        SELECT count(*) FROM withdrawals
        WHERE beneficiary_id = :b
          AND status NOT IN ('COMPLETED', 'CANCELED', 'REFUNDED')
    """), {"b": beneficiary_id}).scalar_one()
    if pending:
        raise DestinationRefused("wallet_has_open_withdrawals", conflict=True)
    row = connection.execute(text("""
        UPDATE beneficiaries SET state = 'DISABLED', verified_at = NULL
        WHERE beneficiary_id = :b RETURNING *
    """), {"b": beneficiary_id}).mappings().one()
    _audit(connection, "OWNER_WALLET_DISABLED", owner_id, row,
           reason="disabled_by_owner")
    return view(row)
