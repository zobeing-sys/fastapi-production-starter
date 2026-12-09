"""
FomoCopy V1 - Cached Trader Discovery and Follow API.

Read-only trader discovery comes from PostgreSQL.

Follow records user intent only.

FOLLOW != COPY
FOLLOW != LIVE MONITORING
FOLLOW != ASSET AUTHORIZATION
FOLLOW != ORDER EXECUTION

No Nansen API calls.
No signing.
No order submission.
No movement of funds.
"""

from datetime import datetime, timezone
from decimal import Decimal
from typing import Annotated

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Query,
    Request,
    status,
)
from sqlalchemy import (
    desc,
    func,
    select,
)

from app.core.dependencies import (
    verify_backend_bearer_token,
)
from app.core.watchlist_signature import (
    verify_watchlist_owner_signature,
)
from app.models.trader_candidate import (
    TraderCandidate,
)
from app.models.trader_discovery_refresh import (
    TraderDiscoveryRefresh,
)
from app.models.trader_metrics_snapshot import (
    TraderMetricsSnapshot,
)
from app.services.trader_follow import (
    MAX_FOLLOWED_TRADERS,
    FollowLimitReachedError,
    TraderNotFoundError,
    follow_trader,
    list_followed_traders,
    unfollow_trader,
)
from app.services.trader_watchlist_service import (
    WatchlistError,
    WatchlistInvalidInput,
)

router = APIRouter(
    prefix="/service/traders",
    tags=["trader-discovery"],
    dependencies=[
        Depends(verify_backend_bearer_token)
    ],
)


MAX_RESULTS = 100

CACHE_FRESH_SECONDS = 3600


def utc_now():
    return datetime.now(timezone.utc)


def as_utc(value):
    if value is None:
        return None

    if value.tzinfo is None:
        return value.replace(
            tzinfo=timezone.utc
        )

    return value.astimezone(
        timezone.utc
    )


def serialize_decimal(value):
    if value is None:
        return None

    if isinstance(value, Decimal):
        return float(value)

    return value


def serialize_datetime(value):
    value = as_utc(value)

    if value is None:
        return None

    return value.isoformat().replace(
        "+00:00",
        "Z",
    )


def normalize_wallet(wallet):
    if not isinstance(wallet, str):
        return None

    normalized = wallet.strip().lower()

    if len(normalized) != 42:
        return None

    if not normalized.startswith("0x"):
        return None

    try:
        int(normalized[2:], 16)

    except ValueError:
        return None

    return normalized


def get_cache_metadata(session):
    """
    Read the latest successful Nansen refresh.

    Failed, running and skipped refreshes do not
    make cached trader data fresh.
    """

    latest = session.execute(
        select(TraderDiscoveryRefresh)
        .where(
            TraderDiscoveryRefresh.source
            == "nansen"
        )
        .where(
            TraderDiscoveryRefresh.status
            == "SUCCESS"
        )
        .order_by(
            desc(
                TraderDiscoveryRefresh.completed_at
            )
        )
        .limit(1)
    ).scalar_one_or_none()

    if latest is None:
        return {
            "cache_status": "EMPTY",
            "cache_age_seconds": None,
            "last_refresh_at": None,
        }

    refreshed_at = as_utc(
        latest.completed_at
    )

    if refreshed_at is None:
        return {
            "cache_status": "UNVERIFIED",
            "cache_age_seconds": None,
            "last_refresh_at": None,
        }

    age = (
        utc_now() - refreshed_at
    ).total_seconds()

    if age < 0:
        cache_status = "UNVERIFIED"

    elif age <= CACHE_FRESH_SECONDS:
        cache_status = "FRESH"

    else:
        cache_status = "STALE"

    return {
        "cache_status": cache_status,
        "cache_age_seconds": max(
            0,
            int(age),
        ),
        "last_refresh_at": (
            serialize_datetime(refreshed_at)
        ),
    }


def get_latest_snapshots(session):
    """
    Return the most recent metrics snapshot
    for each cached trader.
    """

    ranked_snapshot_ids = (
        select(
            TraderMetricsSnapshot.id.label(
                "snapshot_id"
            ),

            func.row_number().over(
                partition_by=(
                    TraderMetricsSnapshot
                    .trader_candidate_id
                ),

                order_by=(
                    TraderMetricsSnapshot
                    .observed_at
                    .desc(),

                    TraderMetricsSnapshot
                    .id
                    .desc(),
                ),
            ).label("row_number"),
        )
        .subquery()
    )

    snapshots = session.execute(
        select(TraderMetricsSnapshot)
        .join(
            ranked_snapshot_ids,

            TraderMetricsSnapshot.id
            == ranked_snapshot_ids.c.snapshot_id,
        )
        .where(
            ranked_snapshot_ids.c.row_number
            == 1
        )
    ).scalars().all()

    return {
        snapshot.trader_candidate_id: snapshot
        for snapshot in snapshots
    }


def build_trader_record(
    candidate,
    snapshot,
):
    """
    Build one truthful cached trader record.

    Missing values remain null.

    top_positions is partial Nansen enrichment.
    It is not a complete current-position inventory.
    """

    if snapshot is None:
        return {
            "wallet": candidate.wallet_address,
            "label": candidate.display_label,
            "source": candidate.source,

            "total_pnl_usd": None,
            "realized_pnl_usd": None,
            "unrealized_pnl_usd": None,
            "roi": None,
            "volume_usd": None,
            "total_trades": None,
            "account_value_usd": None,
            "drawdown": None,
            "top_positions": None,

            "positions_coverage": "UNVERIFIED",
            "metrics_status": "UNAVAILABLE",
            "observed_at": None,
        }

    return {
        "wallet": candidate.wallet_address,
        "label": candidate.display_label,
        "source": candidate.source,

        "total_pnl_usd": serialize_decimal(
            snapshot.total_pnl_usd
        ),

        "realized_pnl_usd": serialize_decimal(
            snapshot.realized_pnl_usd
        ),

        "unrealized_pnl_usd": (
            serialize_decimal(
                snapshot.unrealized_pnl_usd
            )
        ),

        "roi": serialize_decimal(
            snapshot.roi
        ),

        "volume_usd": serialize_decimal(
            snapshot.volume_usd
        ),

        "total_trades": snapshot.total_trades,

        "account_value_usd": (
            serialize_decimal(
                snapshot.account_value_usd
            )
        ),

        "drawdown": serialize_decimal(
            snapshot.drawdown
        ),

        "top_positions": snapshot.top_positions,

        "positions_coverage": (
            "PARTIAL_TOP_POSITIONS"
            if snapshot.top_positions is not None
            else "UNVERIFIED"
        ),

        "metrics_status": snapshot.metrics_status,

        "observed_at": serialize_datetime(
            snapshot.observed_at
        ),
    }


# ============================================================
# CACHED TRADER DISCOVERY
# ============================================================

@router.get(
    "/top",
    summary="Cached Hyperliquid trader leaderboard",
)
def get_top_traders(
    request: Request,
) -> dict:
    """
    Return up to 100 cached trader candidates.

    No external Nansen request is performed.

    The current number of returned traders depends
    entirely on real persisted records.
    """

    session_factory = (
        request.app.state.session_factory
    )

    with session_factory() as session:

        cache = get_cache_metadata(session)

        candidates = session.execute(
            select(TraderCandidate)
            .where(
                TraderCandidate.source
                == "nansen"
            )
        ).scalars().all()

        snapshots = get_latest_snapshots(
            session
        )

        records = []

        for candidate in candidates:

            snapshot = snapshots.get(
                candidate.id
            )

            record = build_trader_record(
                candidate,
                snapshot,
            )

            records.append(record)

        # Rank available total PnL in descending order.
        # Missing PnL is never converted to zero.

        records.sort(
            key=lambda item: (
                item["total_pnl_usd"] is None,

                (
                    -item["total_pnl_usd"]
                    if (
                        item["total_pnl_usd"]
                        is not None
                    )
                    else 0
                ),

                item["wallet"],
            )
        )

        records = records[:MAX_RESULTS]

        for index, record in enumerate(
            records,
            start=1,
        ):
            record["rank"] = index

        if not records:
            cache["cache_status"] = "EMPTY"

        return {
            "data": records,
            "count": len(records),
            "max_results": MAX_RESULTS,

            "ranking_metric": (
                "total_pnl_usd"
            ),

            "ranking_scope": (
                "CACHED_CANDIDATES_ONLY"
            ),

            "cache_status": (
                cache["cache_status"]
            ),

            "cache_age_seconds": (
                cache["cache_age_seconds"]
            ),

            "last_refresh_at": (
                cache["last_refresh_at"]
            ),

            "source": "nansen",
            "trading": "disabled",
        }


# ============================================================
# MY TRADERS
#
# This static route must remain above /{wallet}.
# Otherwise FastAPI could interpret "following" as a wallet.
# ============================================================

@router.get(
    "/following",
    summary="List currently followed traders",
)
def get_following_traders(
    request: Request,
) -> dict:
    """
    Return current Follow relationships.

    No market monitoring is started.

    No external API request is performed.
    """

    session_factory = (
        request.app.state.session_factory
    )

    with session_factory() as session:

        following = list_followed_traders(
            session
        )

        return {
            "data": following,
            "count": len(following),

            "max_followed": (
                MAX_FOLLOWED_TRADERS
            ),

            "remaining_slots": max(
                0,
                MAX_FOLLOWED_TRADERS
                - len(following),
            ),

            "owner": "primary",

            "follow_scope": (
                "INTENT_ONLY"
            ),

            "live_monitoring": False,
            "copy_trading": False,
            "asset_authorization": False,
            "trading": "disabled",
        }


# ============================================================
# FOLLOW
# ============================================================

@router.post(
    "/{wallet}/follow",
    summary="Follow one cached trader",
)
def follow_cached_trader(
    wallet: str,
    request: Request,
) -> dict:
    """
    Follow a cached trader.

    This operation records user intent only.

    It does not activate:
    - live monitoring;
    - copy trading;
    - asset authorization;
    - order execution.
    """

    normalized = normalize_wallet(wallet)

    if normalized is None:
        raise HTTPException(
            status_code=422,
            detail="Invalid trader wallet address",
        )

    session_factory = (
        request.app.state.session_factory
    )

    try:
        with session_factory.begin() as session:

            result = follow_trader(
                session,
                normalized,
            )

    except TraderNotFoundError:
        raise HTTPException(
            status_code=404,
            detail="Trader not found in cache",
        ) from None

    except FollowLimitReachedError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "FOLLOW_LIMIT_REACHED",
                "message": (
                    "Maximum of 10 followed "
                    "traders reached"
                ),
                "max_followed": (
                    MAX_FOLLOWED_TRADERS
                ),
                "silent_eviction": False,
            },
        ) from None

    return {
        **result,

        "max_followed": (
            MAX_FOLLOWED_TRADERS
        ),

        "remaining_slots": max(
            0,
            MAX_FOLLOWED_TRADERS
            - result["followed_count"],
        ),

        "owner": "primary",

        "follow_scope": "INTENT_ONLY",

        "live_monitoring": False,
        "copy_trading": False,
        "asset_authorization": False,
        "trading": "disabled",
    }


# ============================================================
# UNFOLLOW
# ============================================================

@router.delete(
    "/{wallet}/follow",
    summary="Unfollow one cached trader",
)
def unfollow_cached_trader(
    wallet: str,
    request: Request,
    owner_id: Annotated[
        str | None,
        Query(min_length=1, max_length=128),
    ] = None,
) -> dict:
    """
    Unfollow a cached trader and revoke that owner's monitoring consent.

    Historical relationship data is preserved.

    owner_id identifies whose watchlist entry is revoked and requires a
    Base44 owner signature (bodyless route: v1 or v2), exactly like the
    watchlist release route. Without owner_id only the Follow owner's own
    entry is revoked. The entry moves to RELEASING; the slot is freed only
    when the authoritative worker confirms RELEASED.
    """

    normalized = normalize_wallet(wallet)

    if normalized is None:
        raise HTTPException(
            status_code=422,
            detail="Invalid trader wallet address",
        )

    if owner_id is not None:
        verify_watchlist_owner_signature(
            request,
            owner_id,
            request.app.state.settings.watchlist_signing_secret,
        )

    session_factory = (
        request.app.state.session_factory
    )

    try:
        with session_factory.begin() as session:

            result = unfollow_trader(
                session,
                normalized,
                monitoring_owner_id=owner_id,
            )

    except TraderNotFoundError:
        raise HTTPException(
            status_code=404,
            detail="Trader not found in cache",
        ) from None

    except WatchlistInvalidInput:
        raise HTTPException(
            status_code=422,
            detail="Invalid owner ID",
        ) from None

    except WatchlistError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Monitoring revocation could not be completed",
        ) from None

    return {
        **result,

        "max_followed": (
            MAX_FOLLOWED_TRADERS
        ),

        "remaining_slots": max(
            0,
            MAX_FOLLOWED_TRADERS
            - result["followed_count"],
        ),

        "owner": "primary",

        "follow_scope": "INTENT_ONLY",

        "live_monitoring": False,
        "copy_trading": False,
        "asset_authorization": False,
        "trading": "disabled",
    }


# ============================================================
# CACHED TRADER PROFILE
#
# Keep this dynamic route after /top and /following.
# ============================================================

@router.get(
    "/{wallet}",
    summary="Cached trader profile",
)
def get_trader_profile(
    wallet: str,
    request: Request,
) -> dict:
    """
    Return one cached trader profile.

    No external API request is performed.
    """

    normalized = normalize_wallet(wallet)

    if normalized is None:
        raise HTTPException(
            status_code=422,
            detail="Invalid trader wallet address",
        )

    session_factory = (
        request.app.state.session_factory
    )

    with session_factory() as session:

        candidate = session.execute(
            select(TraderCandidate)
            .where(
                TraderCandidate.wallet_address
                == normalized
            )
        ).scalar_one_or_none()

        if candidate is None:
            raise HTTPException(
                status_code=404,
                detail="Trader not found in cache",
            )

        snapshot = session.execute(
            select(TraderMetricsSnapshot)
            .where(
                TraderMetricsSnapshot
                .trader_candidate_id
                == candidate.id
            )
            .order_by(
                TraderMetricsSnapshot
                .observed_at
                .desc(),

                TraderMetricsSnapshot
                .id
                .desc(),
            )
            .limit(1)
        ).scalar_one_or_none()

        cache = get_cache_metadata(
            session
        )

        return {
            "trader": build_trader_record(
                candidate,
                snapshot,
            ),

            "cache_status": (
                cache["cache_status"]
            ),

            "cache_age_seconds": (
                cache["cache_age_seconds"]
            ),

            "last_refresh_at": (
                cache["last_refresh_at"]
            ),

            "trading": "disabled",
        }
