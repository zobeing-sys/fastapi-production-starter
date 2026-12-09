"""
FomoCopy V1 - Trader Follow Service.

FOLLOW != COPY
FOLLOW != LIVE MONITORING
FOLLOW != ASSET AUTHORIZATION
FOLLOW != ORDER EXECUTION

UNFOLLOW AND MONITORING
Following never grants monitoring consent. Unfollowing, however, revokes
the monitoring consent of the owner who unfollows (Prompt 2B section 11):
that owner's watchlist entry moves to RELEASING in the same transaction,
and the authoritative position worker later confirms RELEASED, which is the
only point at which the slot is freed. Only the identified owner's entry is
touched; another owner's monitoring is never stopped, and consent is never
restored automatically (re-monitoring needs a new explicit signed consent).
"""

from datetime import datetime, timezone

from sqlalchemy import func, select, text

from app.models.trader_candidate import TraderCandidate
from app.models.trader_follow import (
    PRIMARY_OWNER_ID,
    TraderFollow,
)
from app.services.audit_journal import (
    TRADER_FOLLOWED,
    TRADER_UNFOLLOWED,
    record_audit,
)
from app.services.trader_watchlist_service import (
    get_entry,
    normalize_owner,
    release_monitoring,
)

MAX_FOLLOWED_TRADERS = 10

OWNER_LOCK_KEY = 74021010


class TraderNotFoundError(Exception):
    pass


class FollowLimitReachedError(Exception):
    pass


def utc_now():
    return datetime.now(timezone.utc)


def _lock_owner(session):
    """
    Serialize Follow/Unfollow mutations for the V1 owner.

    Prevents concurrent requests from bypassing
    the 10-trader limit.
    """

    session.execute(
        text(
            "SELECT pg_advisory_xact_lock(:key)"
        ),
        {"key": OWNER_LOCK_KEY},
    )


def _find_candidate(
    session,
    wallet,
):
    normalized = wallet.strip().lower()

    return session.execute(
        select(TraderCandidate)
        .where(
            TraderCandidate.wallet_address
            == normalized
        )
    ).scalar_one_or_none()


def _find_relationship(
    session,
    trader_candidate_id,
):
    return session.execute(
        select(TraderFollow)
        .where(
            TraderFollow.owner_id
            == PRIMARY_OWNER_ID
        )
        .where(
            TraderFollow.trader_candidate_id
            == trader_candidate_id
        )
    ).scalar_one_or_none()


def followed_count(session):
    """
    Count current FOLLOWED relationships only.
    """

    return session.execute(
        select(
            func.count(TraderFollow.id)
        )
        .where(
            TraderFollow.owner_id
            == PRIMARY_OWNER_ID
        )
        .where(
            TraderFollow.status
            == "FOLLOWED"
        )
    ).scalar_one()


def follow_trader(
    session,
    wallet,
):
    """
    Follow one cached trader.

    Idempotent:
    following an already-followed trader
    does not consume another slot.
    """

    _lock_owner(session)

    candidate = _find_candidate(
        session,
        wallet,
    )

    if candidate is None:
        raise TraderNotFoundError

    relationship = _find_relationship(
        session,
        candidate.id,
    )

    if (
        relationship is not None
        and relationship.status == "FOLLOWED"
    ):
        return {
            "changed": False,
            "status": "FOLLOWED",
            "wallet": candidate.wallet_address,
            "followed_count": followed_count(
                session
            ),
        }

    count = followed_count(session)

    if count >= MAX_FOLLOWED_TRADERS:
        raise FollowLimitReachedError

    timestamp = utc_now()

    if relationship is None:

        relationship = TraderFollow(
            owner_id=PRIMARY_OWNER_ID,
            trader_candidate_id=candidate.id,
            status="FOLLOWED",
            followed_at=timestamp,
            unfollowed_at=None,
        )

        session.add(relationship)

    else:
        relationship.status = "FOLLOWED"
        relationship.followed_at = timestamp
        relationship.unfollowed_at = None

    session.flush()

    record_audit(
        session,
        action=TRADER_FOLLOWED,
        target=candidate.wallet_address,
        actor_type="user",
        actor_id=PRIMARY_OWNER_ID,
        after={
            "status": "FOLLOWED",
            "followed_count": count + 1,
            # FOLLOW is intent only.
            "monitoring_consent": False,
            "asset_authorization": False,
            "trading": "disabled",
        },
    )

    return {
        "changed": True,
        "status": "FOLLOWED",
        "wallet": candidate.wallet_address,
        "followed_count": count + 1,
    }


def _revoke_owner_monitoring(session, candidate, owner_id):
    """Revoke one owner's monitoring consent for this trader, if any.

    Delegates to release_monitoring, which takes the same owner advisory
    lock as the worker and the watchlist API, revokes consent durably and
    moves an active entry to RELEASING. The slot stays reserved until the
    authoritative worker confirms RELEASED.
    """

    entry = get_entry(session, owner_id, candidate.id)

    if entry is None:
        return {
            "owner_id": owner_id,
            "result": "NO_WATCHLIST_ENTRY",
            "consent_revoked": False,
            "release_requested": False,
        }

    result = release_monitoring(
        session,
        owner_id=owner_id,
        wallet=candidate.wallet_address,
    )
    status = result["entry"]["status"]

    return {
        "owner_id": owner_id,
        "result": "REVOKED" if result["changed"] else "ALREADY_REVOKED",
        "consent_revoked": result["entry"]["monitoring_authorized"] is False,
        "release_requested": status == "RELEASING",
        "watchlist_status": status,
        "slot_held_until_worker_confirms": (
            result["entry"]["slot_number"] is not None
        ),
    }


def unfollow_trader(
    session,
    wallet,
    *,
    monitoring_owner_id=None,
):
    """
    Unfollow one trader without deleting history, and revoke monitoring.

    monitoring_owner_id identifies whose watchlist entry to revoke. The
    caller must have authenticated that owner. When omitted, only the
    Follow owner's own entry (PRIMARY_OWNER_ID) is revoked; no other
    owner's monitoring is ever affected.

    Idempotent: repeated Unfollow calls remain safe, and a repeated call
    still revokes consent if it is somehow active again.

    Lock order: Follow owner lock, then the watchlist owner lock (inside
    release_monitoring). No code path takes them in the opposite order.
    """

    revoke_owner = normalize_owner(
        monitoring_owner_id
        if monitoring_owner_id is not None
        else PRIMARY_OWNER_ID
    )

    _lock_owner(session)

    candidate = _find_candidate(
        session,
        wallet,
    )

    if candidate is None:
        raise TraderNotFoundError

    relationship = _find_relationship(
        session,
        candidate.id,
    )

    changed = (
        relationship is not None
        and relationship.status != "UNFOLLOWED"
    )

    if changed:
        previous_status = relationship.status
        relationship.status = "UNFOLLOWED"
        relationship.unfollowed_at = utc_now()
        session.flush()

    monitoring = _revoke_owner_monitoring(
        session,
        candidate,
        revoke_owner,
    )

    count = followed_count(session)

    if changed:
        record_audit(
            session,
            action=TRADER_UNFOLLOWED,
            target=candidate.wallet_address,
            actor_type="user",
            actor_id=PRIMARY_OWNER_ID,
            before={"status": previous_status},
            after={
                "status": "UNFOLLOWED",
                "followed_count": count,
                "history_retained": True,
                "monitoring_owner_id": revoke_owner,
                "monitoring_result": monitoring["result"],
                "release_requested": monitoring["release_requested"],
            },
        )

    return {
        "changed": changed,
        "status": "UNFOLLOWED",
        "wallet": candidate.wallet_address,
        "followed_count": count,
        "monitoring_release": monitoring,
    }


def list_followed_traders(session):
    """
    Return the currently FOLLOWED cached traders.

    No Nansen request.
    No market monitoring.
    """

    rows = session.execute(
        select(
            TraderFollow,
            TraderCandidate,
        )
        .join(
            TraderCandidate,
            TraderCandidate.id
            == TraderFollow.trader_candidate_id,
        )
        .where(
            TraderFollow.owner_id
            == PRIMARY_OWNER_ID
        )
        .where(
            TraderFollow.status
            == "FOLLOWED"
        )
        .order_by(
            TraderFollow.followed_at.asc()
        )
    ).all()

    return [
        {
            "wallet": candidate.wallet_address,
            "label": candidate.display_label,
            "status": relationship.status,
            "followed_at": (
                relationship.followed_at
                .astimezone(timezone.utc)
                .isoformat()
                .replace("+00:00", "Z")
            ),
        }
        for relationship, candidate in rows
    ]
