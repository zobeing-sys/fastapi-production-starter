"""
FomoCopy V1 - Cached Trader Discovery API.

Read-only trader discovery from PostgreSQL.

No Nansen API calls.
No trading.
No signing.
No order execution.
"""

from datetime import datetime, timezone
from decimal import Decimal

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Request,
)

from sqlalchemy import (
    select,
    func,
    desc,
)

from app.core.dependencies import (
    verify_backend_bearer_token,
)

from app.models.trader_candidate import (
    TraderCandidate,
)

from app.models.trader_metrics_snapshot import (
    TraderMetricsSnapshot,
)

from app.models.trader_discovery_refresh import (
    TraderDiscoveryRefresh,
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

    return value.astimezone(timezone.utc)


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


def get_cache_metadata(session):
    """
    Read the latest successful Nansen refresh.

    Failed and skipped refreshes do not
    make cached data fresh.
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
        "cache_age_seconds": (
            max(0, int(age))
        ),
        "last_refresh_at": (
            serialize_datetime(refreshed_at)
        ),
    }


def get_latest_snapshots(session):
    """
    Return the latest snapshot per trader.

    Only actual persisted records are used.
    """

    latest_snapshot_ids = (
        select(
            TraderMetricsSnapshot.id.label(
                "snapshot_id"
            ),
            func.row_number().over(
                partition_by=(
                    TraderMetricsSnapshot.trader_candidate_id
                ),
                order_by=(
                    TraderMetricsSnapshot.observed_at.desc(),
                    TraderMetricsSnapshot.id.desc(),
                ),
            ).label("row_number"),
        )
        .subquery()
    )

    snapshots = session.execute(
        select(TraderMetricsSnapshot)
        .join(
            latest_snapshot_ids,
            TraderMetricsSnapshot.id
            == latest_snapshot_ids.c.snapshot_id,
        )
        .where(
            latest_snapshot_ids.c.row_number == 1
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
    Build a truthful cached trader record.

    NULL metrics remain NULL.

    top_positions is partial Nansen
    enrichment, not a complete positions list.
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

        "unrealized_pnl_usd": serialize_decimal(
            snapshot.unrealized_pnl_usd
        ),

        "roi": serialize_decimal(
            snapshot.roi
        ),

        "volume_usd": serialize_decimal(
            snapshot.volume_usd
        ),

        "total_trades": snapshot.total_trades,

        "account_value_usd": serialize_decimal(
            snapshot.account_value_usd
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

    The number of returned traders depends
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
                TraderCandidate.source == "nansen"
            )
        ).scalars().all()

        snapshots = get_latest_snapshots(session)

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

        # Rank only by available PnL.
        # Missing PnL is never treated as zero.

        records.sort(
            key=lambda item: (
                item["total_pnl_usd"] is None,
                -item["total_pnl_usd"]
                if item["total_pnl_usd"] is not None
                else 0,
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
            "ranking_metric": "total_pnl_usd",
            "ranking_scope": "CACHED_CANDIDATES_ONLY",
            "cache_status": cache["cache_status"],
            "cache_age_seconds": (
                cache["cache_age_seconds"]
            ),
            "last_refresh_at": (
                cache["last_refresh_at"]
            ),
            "source": "nansen",
            "trading": "disabled",
        }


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

    No external API calls.
    """

    normalized = wallet.strip().lower()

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
                TraderMetricsSnapshot.trader_candidate_id
                == candidate.id
            )
            .order_by(
                TraderMetricsSnapshot.observed_at.desc(),
                TraderMetricsSnapshot.id.desc(),
            )
            .limit(1)
        ).scalar_one_or_none()

        cache = get_cache_metadata(session)

        return {
            "trader": build_trader_record(
                candidate,
                snapshot,
            ),
            "cache_status": cache["cache_status"],
            "cache_age_seconds": (
                cache["cache_age_seconds"]
            ),
            "last_refresh_at": (
                cache["last_refresh_at"]
            ),
            "trading": "disabled",
        }
