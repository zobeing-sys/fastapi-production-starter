"""
FomoCopy V1 - Trader Follow Service.

FOLLOW != COPY
FOLLOW != LIVE MONITORING
FOLLOW != ASSET AUTHORIZATION
FOLLOW != ORDER EXECUTION
"""

from datetime import datetime, timezone

from sqlalchemy import func, select, text

from app.models.trader_candidate import TraderCandidate
from app.models.trader_follow import (
    PRIMARY_OWNER_ID,
    TraderFollow,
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

    return {
        "changed": True,
        "status": "FOLLOWED",
        "wallet": candidate.wallet_address,
        "followed_count": count + 1,
    }


def unfollow_trader(
    session,
    wallet,
):
    """
    Unfollow one trader without deleting history.

    Idempotent:
    repeated Unfollow calls remain safe.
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
        relationship is None
        or relationship.status == "UNFOLLOWED"
    ):
        return {
            "changed": False,
            "status": "UNFOLLOWED",
            "wallet": candidate.wallet_address,
            "followed_count": followed_count(
                session
            ),
        }

    relationship.status = "UNFOLLOWED"
    relationship.unfollowed_at = utc_now()

    session.flush()

    return {
        "changed": True,
        "status": "UNFOLLOWED",
        "wallet": candidate.wallet_address,
        "followed_count": followed_count(
            session
        ),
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
