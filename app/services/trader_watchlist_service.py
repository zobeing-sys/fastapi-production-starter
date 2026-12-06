"""
FomoCopy V1 - Durable Trader Watchlist Service.

FOLLOW != MONITORING
MONITORING != TRADING

NO SIGNING.
NO ORDER EXECUTION.
NO FUNDS MOVEMENT.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.models.trader_candidate import TraderCandidate
from app.models.trader_watchlist import (
    MAX_ACTIVE_WALLETS,
    WATCHLIST_STATES,
    TraderWatchlist,
)

RESERVED_STATES = frozenset({
    "REQUESTED",
    "SUBSCRIBING",
    "ACTIVE",
    "DEGRADED",
    "RELEASING",
})

TRANSITIONS = {
    "AVAILABLE": {"REQUESTED"},
    "REQUESTED": {"SUBSCRIBING", "FAILED", "RELEASING"},
    "SUBSCRIBING": {
        "ACTIVE",
        "DEGRADED",
        "FAILED",
        "RELEASING",
    },
    "ACTIVE": {"DEGRADED", "RELEASING"},
    "DEGRADED": {
        "SUBSCRIBING",
        "ACTIVE",
        "FAILED",
        "RELEASING",
    },
    "RELEASING": {"RELEASED"},
    "RELEASED": {"REQUESTED"},
    "FAILED": {"REQUESTED", "RELEASING"},
}


class WatchlistError(Exception):
    pass


class WatchlistLimitReached(WatchlistError):
    pass


class WatchlistTraderNotFound(WatchlistError):
    pass


class WatchlistEntryNotFound(WatchlistError):
    pass


class WatchlistInvalidTransition(WatchlistError):
    pass


class WatchlistInvalidInput(WatchlistError):
    pass


class WatchlistStateConflict(WatchlistError):
    pass


def utc_now() -> datetime:
    return datetime.now(UTC)


def normalize_owner(owner_id: str) -> str:
    if not isinstance(owner_id, str):
        raise WatchlistInvalidInput("Invalid owner ID")

    owner = owner_id.strip()

    if not owner or len(owner) > 128:
        raise WatchlistInvalidInput("Invalid owner ID")

    return owner


def normalize_wallet(wallet: str) -> str:
    if not isinstance(wallet, str):
        raise WatchlistInvalidInput("Invalid wallet")

    normalized = wallet.strip().lower()

    if len(normalized) != 42:
        raise WatchlistInvalidInput("Invalid wallet")

    if not normalized.startswith("0x"):
        raise WatchlistInvalidInput("Invalid wallet")

    try:
        int(normalized[2:], 16)
    except ValueError as exc:
        raise WatchlistInvalidInput("Invalid wallet") from exc

    return normalized


def lock_owner(session: Session, owner_id: str) -> None:
    """
    Serialize owner watchlist changes using PostgreSQL.

    Caller owns the transaction.
    """

    session.execute(
        text(
            "SELECT pg_advisory_xact_lock("
            "hashtext(:namespace), hashtext(:owner_id))"
        ),
        {
            "namespace": "fomocopy_watchlist_v1",
            "owner_id": owner_id,
        },
    )


def get_trader(
    session: Session,
    wallet: str,
) -> TraderCandidate:
    trader = session.execute(
        select(TraderCandidate).where(
            TraderCandidate.wallet_address == wallet
        )
    ).scalar_one_or_none()

    if trader is None:
        raise WatchlistTraderNotFound(
            "Trader not found in candidate cache"
        )

    return trader


def get_entry(
    session: Session,
    owner_id: str,
    trader_candidate_id: UUID,
) -> TraderWatchlist | None:
    return session.execute(
        select(TraderWatchlist).where(
            TraderWatchlist.owner_id == owner_id,
            TraderWatchlist.trader_candidate_id
            == trader_candidate_id,
        )
    ).scalar_one_or_none()


def get_owner_entries(
    session: Session,
    owner_id: str,
) -> list[TraderWatchlist]:
    statement = (
        select(TraderWatchlist)
        .where(TraderWatchlist.owner_id == owner_id)
        .order_by(
            TraderWatchlist.created_at,
            TraderWatchlist.id,
        )
    )

    result = session.execute(statement)

    return list(result.scalars().all())


def serialize_datetime(
    value: datetime | None,
) -> str | None:
    if value is None:
        return None

    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)

    return value.astimezone(UTC).isoformat().replace(
        "+00:00", "Z"
    )


def serialize_entry(
    entry: TraderWatchlist,
) -> dict[str, Any]:
    return {
        "id": str(entry.id),
        "owner_id": entry.owner_id,
        "trader_candidate_id": str(
            entry.trader_candidate_id
        ),
        "wallet_address": entry.wallet_address,
        "status": entry.status,
        "slot_number": entry.slot_number,
        "requested_at": serialize_datetime(
            entry.requested_at
        ),
        "activated_at": serialize_datetime(
            entry.activated_at
        ),
        "last_heartbeat_at": serialize_datetime(
            entry.last_heartbeat_at
        ),
        "last_state_change_at": serialize_datetime(
            entry.last_state_change_at
        ),
        "released_at": serialize_datetime(
            entry.released_at
        ),
        "failure_reason": entry.failure_reason,
        "monitoring_requested": (
            entry.status in RESERVED_STATES
        ),
        "trading_enabled": False,
        "copy_trading_enabled": False,
    }


def list_watchlist(
    session: Session,
    owner_id: str,
) -> dict[str, Any]:
    owner = normalize_owner(owner_id)
    entries = get_owner_entries(session, owner)

    reserved = sum(
        entry.slot_number is not None
        for entry in entries
    )

    return {
        "data": [
            serialize_entry(entry)
            for entry in entries
        ],
        "count": len(entries),
        "reserved_slots": reserved,
        "max_active_wallets": MAX_ACTIVE_WALLETS,
        "remaining_slots": max(
            0,
            MAX_ACTIVE_WALLETS - reserved,
        ),
        "trading": "disabled",
    }


def request_monitoring(
    session: Session,
    *,
    owner_id: str,
    wallet: str,
) -> dict[str, Any]:
    """
    Explicit monitoring request.

    Does not start a worker or subscription.
    """

    owner = normalize_owner(owner_id)
    wallet = normalize_wallet(wallet)

    lock_owner(session, owner)

    trader = get_trader(session, wallet)
    entries = get_owner_entries(session, owner)

    existing = next(
        (
            item
            for item in entries
            if item.trader_candidate_id == trader.id
        ),
        None,
    )

    if existing is not None:
        if existing.status in RESERVED_STATES:
            return {
                "changed": False,
                "entry": serialize_entry(existing),
                "trading": "disabled",
            }

        if existing.status not in {
            "AVAILABLE",
            "RELEASED",
            "FAILED",
        }:
            raise WatchlistInvalidTransition(
                "Monitoring request not allowed"
            )

        if existing.slot_number is not None:
            raise WatchlistStateConflict(
                "Existing slot must be released first"
            )

    used_slots = {
        item.slot_number
        for item in entries
        if item.slot_number is not None
    }

    available = [
        slot
        for slot in range(1, MAX_ACTIVE_WALLETS + 1)
        if slot not in used_slots
    ]

    if not available:
        raise WatchlistLimitReached(
            "Maximum monitoring slots reached"
        )

    now = utc_now()
    selected_slot = available[0]

    if existing is None:
        entry = TraderWatchlist(
            owner_id=owner,
            trader_candidate_id=trader.id,
            wallet_address=wallet,
            status="REQUESTED",
            slot_number=selected_slot,
            requested_at=now,
            last_state_change_at=now,
        )
        session.add(entry)
   
    else:
        entry = existing
        entry.status = "REQUESTED"
        entry.slot_number = selected_slot
        entry.requested_at = now
        entry.activated_at = None
        entry.last_heartbeat_at = None
        entry.released_at = None
        entry.failure_reason = None
        entry.last_state_change_at = now

    session.flush()

    return {
        "changed": True,
        "(entry),
        "trading": "disabled",
    }


def transition_monitoring(
    session: Session,
    *,
    owner_id: str,
    wallet: str,
    new_status: str,
    failure_reason: str | None = None,
) -> dict[str, Any]:
    """
    Controlled lifecycle transition.

    Worker-controlled transitions must only be
    called by trusted backend components.
    """

    owner = normalize_owner(owner_id)
    wallet = normalize_wallet(wallet)

    if new_status not in WATCHLIST_STATES:
        raise WatchlistInvalidInput(
            "Invalid watchlist state"
        )

    if failure_reason is not None:
        if not isinstance(failure_reason, str):
            raise WatchlistInvalidInput(
                "Invalid failure reason"
            )

        if len(failure_reason) > 255:
            raise WatchlistInvalidInput(
                "Failure reason too long"
            )

    lock_owner(session, owner)

    trader = get_trader(session, wallet)
    entry = get_entry(session, owner, trader.id)

    if entry is None:
        raise WatchlistEntryNotFound(
            "Watchlist entry not found"
        )

    previous = entry.status

    if previous == new_status:
        return {
            "changed": False,
            "entry": serialize_entry(entry),
            "trading": "disabled",
        }

    if new_status not in TRANSITIONS.get(previous, set()):
        raise WatchlistInvalidTransition(
            f"Transition not allowed: "
            f"{previous} -> {new_status}"
        )

    if new_status in RESERVED_STATES:
        if entry.slot_number is None:
            raise WatchlistStateConflict(
                "Reserved slot required"
            )

    now = utc_now()

    entry.status = new_status
    entry.last_state_change_at = now

    if new_status == "ACTIVE":
        entry.activated_at = now
        entry.last_heartbeat_at = now
        entry.failure_reason = None

    elif new_status in {"DEGRADED", "FAILED"}:
        entry.failure_reason = failure_reason

    elif new_status == "RELEASED":
        entry.slot_number = None
        entry.released_at = now

    elif new_status == "SUBSCRIBING":
        entry.failure_reason = None

    session.flush()

    return {
        "changed": True,
        "previous_status": previous,
        "entry": serialize_entry(entry),
        "trading": "disabled",
    }


def release_monitoring(
    session: Session,
    *,
    owner_id: str,
    wallet: str,
) -> dict[str, Any]:
    """
    Request termination.

    Slot remains reserved until release confirmation.
    """

    owner = normalize_owner(owner_id)
    wallet = normalize_wallet(wallet)

    lock_owner(session, owner)

    trader = get_trader(session, wallet)
    entry = get_entry(session, owner, trader.id)

    if entry is None:
        raise WatchlistEntryNotFound(
            "Watchlist entry not found"
        )

    if entry.status in {
        "AVAILABLE",
        "RELEASED",
        "RELEASING",
    }:
        return {
            "changed": False,
            "entry": serialize_entry(entry),
            "trading": "disabled",
        }

    previous = entry.status

    entry.status = "RELEASING"
    entry.last_state_change_at = utc_now()

    session.flush()

    return {
        "changed": True,
        "previous_status": previous,
        "entry": serialize_entry(entry),
        "trading": "disabled",
    }


def confirm_release(
    session: Session,
    *,
    owner_id: str,
    wallet: str,
) -> dict[str, Any]:
    """
    Confirm actual monitoring termination.

    Trusted worker use only.
    """

    return transition_monitoring(
        session,
        owner_id=owner_id,
        wallet=wallet,
        new_status="RELEASED",
    )


def record_monitoring_heartbeat(
    session: Session,
    *,
    owner_id: str,
    wallet: str,
) -> dict[str, Any]:
    """
    Persist heartbeat for an ACTIVE monitoring entry.
    """

    owner = normalize_owner(owner_id)
    wallet = normalize_wallet(wallet)

    lock_owner(session, owner)

    trader = get_trader(session, wallet)
    entry = get_entry(session, owner, trader.id)

    if entry is None:
        raise WatchlistEntryNotFound(
            "Watchlist entry not found"
        )

    if entry.status != "ACTIVE":
        raise WatchlistInvalidTransition(
            "Heartbeat requires ACTIVE state"
        )

    entry.last_heartbeat_at = utc_now()

    session.flush()

    return {
        "updated": True,
        "entry": serialize_entry(entry),
        "trading": "disabled",
    }
