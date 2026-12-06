"""
FomoCopy V1 - Durable Trader Watchlist Service.

DAY-1 MONITORING CONTROL PLANE.

FOLLOW != MONITORING
MONITORING != TRADING

Features:
- Explicit monitoring requests
- Maximum 10 reserved monitoring slots per owner
- PostgreSQL transaction-level locking
- Durable lifecycle states
- No silent wallet eviction
- Safe slot release
- No automatic activation from Follow

NO TRADING.
NO SIGNING.
NO ORDER EXECUTION.
NO FUNDS MOVEMENT.
"""

from __future__ import annotations

from datetime import datetime, timezone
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
    "REQUESTED": {
        "SUBSCRIBING",
        "FAILED",
        "RELEASING",
    },
    "SUBSCRIBING": {
        "ACTIVE",
        "DEGRADED",
        "FAILED",
        "RELEASING",
    },
    "ACTIVE": {
        "DEGRADED",
        "RELEASING",
    },
    "DEGRADED": {
        "SUBSCRIBING",
        "ACTIVE",
        "FAILED",
        "RELEASING",
    },
    "RELEASING": {"RELEASED"},
    "RELEASED": {"REQUESTED"},
    "FAILED": {
        "REQUESTED",
        "RELEASING",
    },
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
    return datetime.now(timezone.utc)


def normalize_owner(owner_id: str) -> str:
    if not isinstance(owner_id, str):
        raise WatchlistInvalidInput(
            "Owner ID must be a string"
        )

    owner = owner_id.strip()

    if not owner or len(owner) > 128:
        raise WatchlistInvalidInput(
            "Invalid owner ID"
        )

    return owner


def normalize_wallet(wallet: str) -> str:
    if not isinstance(wallet, str):
        raise WatchlistInvalidInput(
            "Wallet must be a string"
        )

    normalized = wallet.strip().lower()

    if (
        len(normalized) != 42
        or not normalized.startswith("0x")
    ):
        raise WatchlistInvalidInput(
            "Invalid wallet address"
        )

    try:
        int(normalized[2:], 16)
    except ValueError as exc:
        raise WatchlistInvalidInput(
            "Invalid wallet address"
        ) from exc

    return normalized


def lock_owner(
    session: Session,
    owner_id: str,
) -> None:
    """
    Serialize slot allocation for one owner.

    PostgreSQL transaction-level advisory lock.

    The caller must own the surrounding transaction.
    """

    session.execute(
        text(
            "SELECT pg_advisory_xact_lock("
            "hashtext(:namespace), "
            "hashtext(:owner_id)"
            ")"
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
        select(TraderWatchlist)
        .where(
            TraderWatchlist.owner_id == owner_id
        )
        .where(
            TraderWatchlist.trader_candidate_id
            == trader_candidate_id
        )
    ).scalar_one_or_none()


def get_owner_entries(
    session: Session,
    owner_id: str,
) -> list[TraderWatchlist]:

    return list(
        session.execute(
            select(TraderWatchlist)
            .where(
                TraderWatchlist.owner_id == owner_id
            )
            .order_by(
                TraderWatchlist.created_at,
                TraderWatchlist.id,
            )
        ).scalars().all()
    )


def serialize_datetime(
    value: datetime | None,
) -> str | None:

    if value is None:
        return None

    if value.tzinfo is None:
        value = value.replace(
            tzinfo=timezone.utc
        )

    return value.astimezone(
        timezone.utc
    ).isoformat().replace(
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

    entries = get_owner_entries(
        session,
        owner,
    )

    reserved = [
        entry
        for entry in entries
        if entry.slot_number is not None
    ]

    return {
        "data": [
            serialize_entry(entry)
            for entry in entries
        ],
        "count": len(entries),
        "reserved_slots": len(reserved),
        "max_active_wallets": MAX_ACTIVE_WALLETS,
        "remaining_slots": max(
            0,
            MAX_ACTIVE_WALLETS - len(reserved),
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
    Explicitly request monitoring.

    Does not start a worker or subscription.

    The caller must use a transaction:

        with session_factory.begin() as session:
            request_monitoring(...)

    Never commits internally.
    """

    owner = normalize_owner(owner_id)
    normalized_wallet = normalize_wallet(wallet)

    lock_owner(
        session,
        owner,
    )

    trader = get_trader(
        session,
        normalized_wallet,
    )

    entries = get_owner_entries(
        session,
        owner,
    )

    existing = next(
        (
            entry
            for entry in entries
            if entry.trader_candidate_id == trader.id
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

    used_slots = {
        entry.slot_number
        for entry in entries
        if entry.slot_number is not None
    }

    available_slots = [
        number
        for number in range(
            1,
            MAX_ACTIVE_WALLETS + 1,
        )
        if number not in used_slots
    ]

    if not available_slots:
        raise WatchlistLimitReached(
            "Maximum monitoring slots reached"
        )

    now = utc_now()

    if existing is None:
        entry = TraderWatchlist(
            owner_id=owner,
            trader_candidate_id=trader.id,
            wallet_address=normalized_wallet,
            status="REQUESTED",
            slot_number=available_slots[0],
            requested_at=now,
            last_state_change_at=now,
        )

        session.add(entry)

    else:
        entry = existing
        entry.status = "REQUESTED"
        entry.slot_number = available_slots[0]
        entry.requested_at = now
        entry.activated_at = None
        entry.last_heartbeat_at = None
        entry.released_at = None
        entry.failure_reason = None
        entry.last_state_change_at = now

    session.flush()

    return {
        "changed": True,
        "entry": serialize_entry(entry),
        "trading": "disabled",
    }


def transition_monitoring(
    session: Session,
    *,
    owner_id: str,
    wallet: str,
    new__reason: str | None = None,
) -> dict[str, Any]:
    """
    Perform a controlled watchlist transition.

    The caller must own the transaction.

    ACTIVE is a lifecycle state, not trading
    authorization.

    The caller is responsible for proving that
    any corresponding monitoring subscription
    has actually reached the requested state.
    """

    owner = normalize_owner(owner_id)
    normalized_wallet = normalize_wallet(wallet)

    if new_status not in WATCHLIST_STATES:
        raise WatchlistInvalidInput(
            "Invalid watchlist state"
        )

    if (
        failure_reason is not None
        and (
            not isinstance(failure_reason, str)
            or len(failure_reason) > 255
        )
    ):
        raise WatchlistInvalidInput(
            "Invalid failure reason"
        )

    lock_owner(
        session,
        owner,
    )

    trader = get_trader(
        session,
        normalized_wallet,
    )

    entry = get_entry(
        session,
        owner,
        trader.id,
    )

    if entry is None:
        raise WatchlistEntryNotFound(
            "Watchlist entry not found"
        )

    current_status = entry.status

    if current_status == new_status:
        return {
            "changed": False,
            "entry": serialize_entry(entry),
            "trading": "disabled",
        }

    allowed = TRANSITIONS.get(
        current_status,
        set(),
    )

    if new_status not in allowed:
        raise WatchlistInvalidTransition(
            f"Transition not allowed: "
            f"{current_status} -> {new_status}"
        )

    if (
        new_status in RESERVED_STATES
        and entry.slot_number is None
    ):
        raise WatchlistStateConflict(
            "Reserved monitoring slot required"
        )

    now = utc_now()

    entry.status = new_status
    entry.last_state_change_at = now

    if new_status == "ACTIVE":
        entry.activated_at = now
        entry.last_heartbeat_at = now
        entry.failure_reason = None

    elif new_status == "DEGRADED":
        entry.failure_reason = failure_reason

    elif new_status == "FAILED":
        entry.failure_reason = failure_reason

        # Keep the slot reserved until an explicit
        # release transition completes.

    elif new_status == "RELEASED":
        entry.slot_number = None
        entry.released_at = now

    elif new_status == "SUBSCRIBING":
        entry.failure_reason = None

    session.flush()

    return {
        "changed": True,
        "previous_status": current_status,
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
    Request a safe monitoring release.

    Does not silently terminate a subscription.

    Slot remains reserved during RELEASING.

    The worker must confirm termination before
    transitioning to RELEASED.
    """

    owner = normalize_owner(owner_id)
    normalized_wallet = normalize_wallet(wallet)

    lock_owner(
        session,
        owner,
    )

    trader = get_trader(
        session,
        normalized_wallet,
    )

    entry = get_entry(
        session,
        owner,
        trader.id,
    )

    if entry is None:
        raise WatchlistEntryNotFound(
            "Watchlist entry not found"
        )

    if entry.status in {
        "RELEASED",
        "AVAILABLE",
    }:
        return {
            "changed": False,
            "entry": serialize_entry(entry),
            "trading": "disabled",
        }

    if entry.status == "RELEASING":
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
    Confirm that monitoring has stopped.

    Must be called only after the worker has
    actually terminated the subscription.

    Releases the reserved slot.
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

    Does not change monitoring authorization.
    """

    owner = normalize_owner(owner_id)
    normalized_wallet = normalize_wallet(wallet)

    lock_owner(
        session,
        owner,
    )

    trader = get_trader(
        session,
        normalized_wallet,
    )

    entry = get_entry(
        session,
        owner,
        trader.id,
    )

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
