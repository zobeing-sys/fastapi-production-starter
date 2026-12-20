"""FomoCopy Day-1 Watchlist Service.

Explicit owner consent for monitoring only.

GLOBAL CAPACITY
At most MAX_ACTIVE_WALLETS (10) distinct source wallets may hold a
monitoring slot at once, across ALL owners. A wallet holds capacity from
the moment a slot is reserved (REQUESTED) until the worker confirms
RELEASED; FAILED rows that still hold a slot keep holding capacity, because
the worker may move them back to REQUESTED without a new reservation.
Capacity is checked under one global PostgreSQL advisory lock before any
reservation is accepted, so concurrent requests cannot exceed it. When
capacity is exhausted the request is rejected; nothing is ever evicted.

SHARED WALLETS (one owner per monitored wallet)
A source wallet may hold a monitoring slot for only one owner at a time.
This formalizes the invariant the position worker already enforced at
activation (WALLET_ACTIVE_FOR_OTHER_OWNER); it is now enforced at
reservation so a second owner is told immediately instead of being left
in SUBSCRIBING forever. Consent remains owner-specific: every owner must
grant their own consent, and one owner's consent or release never affects
another owner's row. Sharing one observed wallet between several owners is
an open product decision and is NOT implemented.

FOLLOW != MONITORING
MONITORING != TRADING

No signing, order execution, or funds movement.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.models.trader_candidate import TraderCandidate
from app.models.trader_watchlist import (
    MAX_ACTIVE_WALLETS,
    WATCHLIST_STATES,
    TraderWatchlist,
)
from app.services.audit_journal import (
    MONITORING_CONSENT_REVOKED,
    WATCHLIST_FULL_ATTEMPT,
    WATCHLIST_MONITORING_ACTIVATED,
    WATCHLIST_SLOT_RELEASED,
    WATCHLIST_SLOT_REQUESTED,
    record_audit,
)

RESERVED_STATES = frozenset(
    {
        "REQUESTED",
        "SUBSCRIBING",
        "ACTIVE",
        "DEGRADED",
        "RELEASING",
    }
)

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
    "FAILED": {
        "REQUESTED",
        "RELEASING",
    },
    "RELEASING": {"RELEASED"},
    "RELEASED": {"REQUESTED"},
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


class WatchlistConsentRequired(WatchlistError):
    pass


class WatchlistGlobalCapacityReached(WatchlistLimitReached):
    """All global monitoring capacity is held by other wallets."""


class WatchlistWalletUnavailable(WatchlistStateConflict):
    """The wallet already holds a monitoring slot for another owner."""


WORKER_AUDIT_ACTOR = "position-monitor-primary"

CAPACITY_LOCK_NAMESPACE = "fomocopy_watchlist_capacity_v1"
CAPACITY_LOCK_KEY = "global"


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

    wallet = wallet.strip().lower()

    if len(wallet) != 42 or not wallet.startswith("0x"):
        raise WatchlistInvalidInput("Invalid wallet")

    try:
        int(wallet[2:], 16)
    except ValueError as exc:
        raise WatchlistInvalidInput("Invalid wallet") from exc

    return wallet


def lock_owner(session: Session, owner_id: str) -> None:
    """Serialize owner watchlist changes within a transaction."""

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


def lock_global_capacity(session: Session) -> None:
    """
    Serialize every slot reservation across all owners.

    Taken BEFORE the owner lock by request_monitoring (the only code path
    that reserves a slot) and by grant_monitoring_consent (which the API
    runs in the same transaction), so lock order is always
    capacity -> owner. Paths that only take the owner lock (release,
    transition, heartbeat, worker) never take the capacity lock, so they
    cannot participate in a lock-order cycle.
    """

    session.execute(
        text(
            "SELECT pg_advisory_xact_lock("
            "hashtext(:namespace), hashtext(:key))"
        ),
        {
            "namespace": CAPACITY_LOCK_NAMESPACE,
            "key": CAPACITY_LOCK_KEY,
        },
    )


def slot_holders(session) -> dict[str, set[str]]:
    """
    Map each wallet that currently holds a monitoring slot to its owners.

    Accepts a Session or a Core Connection.
    """

    rows = session.execute(
        select(
            func.lower(TraderWatchlist.wallet_address),
            TraderWatchlist.owner_id,
        ).where(TraderWatchlist.slot_number.is_not(None))
    ).all()

    holders: dict[str, set[str]] = {}

    for wallet, owner in rows:
        holders.setdefault(wallet, set()).add(owner)

    return holders


def capacity_evidence(session) -> dict[str, Any]:
    """
    Global capacity usage and integrity evidence for health reporting.

    integrity is REQUIRES_REVIEW when stored rows violate the global cap or
    the one-owner-per-wallet invariant (legacy data or a bypassed service).
    """

    holders = slot_holders(session)
    shared = sorted(
        wallet for wallet, owners in holders.items() if len(owners) > 1
    )
    used = len(holders)

    return {
        "max_wallets": MAX_ACTIVE_WALLETS,
        "reserved_wallets": used,
        "remaining_wallets": max(0, MAX_ACTIVE_WALLETS - used),
        "over_capacity": used > MAX_ACTIVE_WALLETS,
        "wallets_with_multiple_owners": len(shared),
        "integrity": (
            "REQUIRES_REVIEW"
            if used > MAX_ACTIVE_WALLETS or shared
            else "CONSISTENT"
        ),
    }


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
            "Trader not found in cache"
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

    result = session.execute(
        select(TraderWatchlist)
        .where(TraderWatchlist.owner_id == owner_id)
        .order_by(
            TraderWatchlist.created_at,
            TraderWatchlist.id,
        )
    )

    return list(result.scalars().all())


def serialize_datetime(
    value: datetime | None,
) -> str | None:

    if value is None:
        return None

    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)

    return (
        value.astimezone(UTC)
        .isoformat()
        .replace("+00:00", "Z")
    )


def has_monitoring_consent(
    entry: TraderWatchlist,
) -> bool:
    """Check durable explicit monitoring authorization."""

    return (
        entry.monitoring_authorized is True
        and entry.consent_granted_at is not None
        and entry.consent_revoked_at is None
    )


def require_monitoring_consent(
    entry: TraderWatchlist,
) -> None:

    if not has_monitoring_consent(entry):
        raise WatchlistConsentRequired(
            "Explicit monitoring consent required"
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
        "monitoring_authorized": has_monitoring_consent(
            entry
        ),
        "consent_granted_at": serialize_datetime(
            entry.consent_granted_at
        ),
        "consent_revoked_at": serialize_datetime(
            entry.consent_revoked_at
        ),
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

    entries = get_owner_entries(
        session,
        normalize_owner(owner_id),
    )

    reserved = sum(
        entry.slot_number is not None
        for entry in entries
    )

    global_reserved = len(slot_holders(session))
    global_remaining = max(0, MAX_ACTIVE_WALLETS - global_reserved)

    return {
        "data": [
            serialize_entry(entry)
            for entry in entries
        ],
        "count": len(entries),
        "reserved_slots": reserved,
        "max_active_wallets": MAX_ACTIVE_WALLETS,
        # Never advertise more room than the global cap allows.
        "remaining_slots": min(
            max(0, MAX_ACTIVE_WALLETS - reserved),
            global_remaining,
        ),
        "global_reserved_wallets": global_reserved,
        "global_remaining_wallets": global_remaining,
        "trading": "disabled",
    }


def grant_monitoring_consent(
    session: Session,
    *,
    owner_id: str,
    wallet: str,
) -> dict[str, Any]:
    """
    Durably record explicit owner consent for read-only monitoring.

    The caller must have authenticated the owner AND received an explicit
    monitoring authorization from that owner before calling this.
    Consent is never inferred from FOLLOW or from a watchlist status.

    Granting consent does not reserve a slot or start monitoring.

    A revoked authorization whose slot is still held (RELEASING) cannot be
    re-granted until the worker confirms the release, so a revocation can
    never be silently undone mid-release.
    """

    owner = normalize_owner(owner_id)
    wallet = normalize_wallet(wallet)

    # Same lock order as request_monitoring (capacity -> owner). The API
    # grants consent and reserves a slot in one transaction; taking the owner
    # lock first here would invert the order and can deadlock against a
    # concurrent reservation for the same owner.
    lock_global_capacity(session)
    lock_owner(session, owner)

    trader = get_trader(session, wallet)

    entry = get_entry(
        session,
        owner,
        trader.id,
    )

    now = utc_now()

    if entry is None:
        entry = TraderWatchlist(
            owner_id=owner,
            trader_candidate_id=trader.id,
            wallet_address=wallet,
            status="AVAILABLE",
            slot_number=None,
            monitoring_authorized=True,
            consent_granted_at=now,
            consent_revoked_at=None,
            last_state_change_at=now,
        )
        session.add(entry)
        session.flush()

        return {
            "changed": True,
            "entry": serialize_entry(entry),
            "trading": "disabled",
        }

    if has_monitoring_consent(entry):
        return {
            "changed": False,
            "entry": serialize_entry(entry),
            "trading": "disabled",
        }

    if entry.status == "RELEASING" or (
        entry.consent_revoked_at is not None
        and entry.slot_number is not None
    ):
        raise WatchlistStateConflict(
            "Revoked monitoring must finish releasing "
            "before consent can be granted again"
        )

    entry.monitoring_authorized = True
    entry.consent_granted_at = now
    entry.consent_revoked_at = None

    session.flush()

    return {
        "changed": True,
        "entry": serialize_entry(entry),
        "trading": "disabled",
    }


def request_monitoring(
    session: Session,
    *,
    owner_id: str,
    wallet: str,
) -> dict[str, Any]:
    """
    Request monitoring without granting consent.

    Consent must already exist in durable storage.

    Global capacity and wallet exclusivity are checked under the global
    capacity lock before the slot is reserved. A full system rejects the
    request; it never evicts another wallet.

    The caller must authenticate the owner.
    """

    owner = normalize_owner(owner_id)
    wallet = normalize_wallet(wallet)

    lock_global_capacity(session)
    lock_owner(session, owner)

    trader = get_trader(session, wallet)

    entries = get_owner_entries(session, owner)

    existing = next(
        (
            entry
            for entry in entries
            if entry.trader_candidate_id == trader.id
        ),
        None,
    )

    if existing is None:
        raise WatchlistConsentRequired(
            "Monitoring consent must be granted "
            "before creating a monitoring request"
        )

    require_monitoring_consent(existing)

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

    used = {
        entry.slot_number
        for entry in entries
        if entry.slot_number is not None
    }

    slot = next(
        (
            number
            for number in range(
                1,
                MAX_ACTIVE_WALLETS + 1,
            )
            if number not in used
        ),
        None,
    )

    if slot is None:
        raise WatchlistLimitReached(
            "Maximum monitoring slots reached"
        )

    holders = slot_holders(session)
    other_owners = holders.get(wallet, set()) - {owner}

    if other_owners:
        raise WatchlistWalletUnavailable(
            "Wallet is already reserved for monitoring"
        )

    if len(holders) >= MAX_ACTIVE_WALLETS:
        raise WatchlistGlobalCapacityReached(
            "Global monitoring capacity reached"
        )

    now = utc_now()

    entry = existing
    previous_status = entry.status

    entry.status = "REQUESTED"
    entry.slot_number = slot
    entry.requested_at = now
    entry.activated_at = None
    entry.last_heartbeat_at = None
    entry.released_at = None
    entry.failure_reason = None
    entry.last_state_change_at = now

    session.flush()

    record_audit(
        session,
        action=WATCHLIST_SLOT_REQUESTED,
        target=wallet,
        actor_type="user",
        actor_id=owner,
        before={"status": previous_status},
        after={
            "status": entry.status,
            "slot_number": slot,
            "global_reserved_wallets": len(set(holders) | {wallet}),
            "max_wallets": MAX_ACTIVE_WALLETS,
        },
    )

    return {
        "changed": True,
        "entry": serialize_entry(entry),
        "trading": "disabled",
    }


def record_watchlist_full_attempt(
    session: Session,
    *,
    owner_id: str,
    wallet: str,
    reason: str,
) -> None:
    """Journal a rejected reservation because capacity was exhausted.

    The rejected request's own transaction is rolled back (no consent and no
    slot are stored), so callers record this in a separate transaction.
    No wallet is evicted and no other owner's row is touched.
    """

    owner = normalize_owner(owner_id)
    wallet = normalize_wallet(wallet)
    record_audit(
        session,
        action=WATCHLIST_FULL_ATTEMPT,
        target=wallet,
        actor_type="user",
        actor_id=owner,
        after={
            "result": "REJECTED",
            "reason": reason,
            "global_reserved_wallets": len(slot_holders(session)),
            "max_wallets": MAX_ACTIVE_WALLETS,
            "silent_eviction": False,
        },
    )


def transition_monitoring(
    session: Session,
    *,
    owner_id: str,
    wallet: str,
    new_status: str,
    failure_reason: str | None = None,
) -> dict[str, Any]:
    """Trusted worker-controlled state transition."""

    owner = normalize_owner(owner_id)
    wallet = normalize_wallet(wallet)

    if new_status not in WATCHLIST_STATES:
        raise WatchlistInvalidInput(
            "Invalid watchlist state"
        )

    if failure_reason is not None:
        if (
            not isinstance(failure_reason, str)
            or len(failure_reason) > 255
        ):
            raise WatchlistInvalidInput(
                "Invalid failure reason"
            )

    lock_owner(session, owner)

    trader = get_trader(session, wallet)

    entry = get_entry(
        session,
        owner,
        trader.id,
    )

    if entry is None:
        raise WatchlistEntryNotFound(
            "Watchlist entry not found"
        )

    previous = entry.status

    if new_status in {
        "REQUESTED",
        "SUBSCRIBING",
        "ACTIVE",
        "DEGRADED",
    }:
        require_monitoring_consent(entry)

    if previous == new_status:
        return {
            "changed": False,
            "entry": serialize_entry(entry),
            "trading": "disabled",
        }

    if new_status not in TRANSITIONS.get(
        previous,
        set(),
    ):
        raise WatchlistInvalidTransition(
            f"Transition not allowed: "
            f"{previous} -> {new_status}"
        )

    if (
        new_status in RESERVED_STATES
        and entry.slot_number is None
    ):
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
        record_audit(
            session,
            action=WATCHLIST_MONITORING_ACTIVATED,
            target=wallet,
            actor_id=WORKER_AUDIT_ACTOR,
            before={"status": previous, "slot_number": entry.slot_number},
            after={
                "status": "ACTIVE",
                "slot_number": entry.slot_number,
                "owner_id": owner,
                "monitoring_authorized": has_monitoring_consent(entry),
                "trading": "disabled",
            },
        )

    elif new_status in {"DEGRADED", "FAILED"}:
        entry.failure_reason = failure_reason

    elif new_status == "RELEASED":
        released_slot = entry.slot_number
        entry.slot_number = None
        entry.released_at = now
        record_audit(
            session,
            action=WATCHLIST_SLOT_RELEASED,
            target=wallet,
            actor_id=WORKER_AUDIT_ACTOR,
            before={"status": previous, "slot_number": released_slot},
            after={
                "status": "RELEASED",
                "slot_number": None,
                "owner_id": owner,
                "monitoring_authorized": has_monitoring_consent(entry),
            },
        )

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
    Revoke monitoring authorization immediately.

    Consent is revoked durably in the same transaction, so the worker
    stops observing before the slot is released. The slot remains
    reserved until the worker confirms the release.

    The caller must authenticate the owner.
    """

    owner = normalize_owner(owner_id)
    wallet = normalize_wallet(wallet)

    lock_owner(session, owner)

    trader = get_trader(session, wallet)

    entry = get_entry(
        session,
        owner,
        trader.id,
    )

    if entry is None:
        raise WatchlistEntryNotFound(
            "Watchlist entry not found"
        )

    now = utc_now()

    consent_changed = (
        entry.monitoring_authorized is True
        or (
            entry.consent_granted_at is not None
            and entry.consent_revoked_at is None
        )
    )

    entry.monitoring_authorized = False

    if consent_changed:
        entry.consent_revoked_at = now

    previous = entry.status
    releasing = previous not in {"AVAILABLE", "RELEASED", "RELEASING"}

    if consent_changed or releasing:
        record_audit(
            session,
            action=MONITORING_CONSENT_REVOKED,
            target=wallet,
            actor_type="user",
            actor_id=owner,
            before={"status": previous, "consent_active": consent_changed},
            after={
                "status": "RELEASING" if releasing else previous,
                "consent_active": False,
                # The slot stays reserved until the worker confirms RELEASED.
                "slot_number": entry.slot_number,
            },
        )

    if not releasing:
        session.flush()

        return {
            "changed": consent_changed,
            "entry": serialize_entry(entry),
            "trading": "disabled",
        }

    entry.status = "RELEASING"
    entry.last_state_change_at = now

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
    """Trusted worker confirms monitoring has stopped."""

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

    owner = normalize_owner(owner_id)
    wallet = normalize_wallet(wallet)

    lock_owner(session, owner)

    trader = get_trader(session, wallet)

    entry = get_entry(
        session,
        owner,
        trader.id,
    )

    if entry is None:
        raise WatchlistEntryNotFound(
            "Watchlist entry not found"
        )

    require_monitoring_consent(entry)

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
