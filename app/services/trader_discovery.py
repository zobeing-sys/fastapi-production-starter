"""
FomoCopy V1 - Trader Discovery

Manual Nansen leaderboard refresh.

No automatic API calls.
No trading.
No signing.
No order execution.
"""

import json
import os
import re

from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from sqlalchemy import select, text

from app.models.trader_candidate import TraderCandidate
from app.models.trader_metrics_snapshot import TraderMetricsSnapshot
from app.models.trader_discovery_refresh import TraderDiscoveryRefresh


NANSEN_URL = (
    "https://api.nansen.ai/api/v1/perp-leaderboard"
)

SOURCE = "nansen"

COOLDOWN_HOURS = 24

MAX_DAILY_CREDITS = 10

MAX_TRADERS_PER_REQUEST = 5

LOCK_KEY = 74021005

WALLET_PATTERN = re.compile(
    r"^0x[0-9a-f]{40}$"
)


def utc_now():
    return datetime.now(timezone.utc)


def normalize_wallet(value):
    if not isinstance(value, str):
        return None

    wallet = value.strip().lower()

    if not WALLET_PATTERN.fullmatch(wallet):
        return None

    return wallet


def decimal_or_none(value):
    if value is None or isinstance(value, bool):
        return None

    try:
        result = Decimal(str(value))

        if not result.is_finite():
            return None

        return result

    except (InvalidOperation, ValueError, TypeError):
        return None


def integer_or_none(value):
    if value is None or isinstance(value, bool):
        return None

    try:
        result = int(value)

        if result < 0:
            return None

        if Decimal(str(value)) != result:
            return None

        return result

    except (ValueError, TypeError, InvalidOperation):
        return None


def metric_status(row):
    fields = [
        "total_pnl",
        "realized_pnl_usd",
        "unrealized_pnl_usd",
        "roi",
        "volume_usd",
        "total_trades",
        "account_value",
    ]

    available = sum(
        row.get(field) is not None
        for field in fields
    )

    if available == 0:
        return "UNAVAILABLE"

    if available == len(fields):
        return "AVAILABLE"

    return "PARTIAL"


def save_traders(session, rows, observed_at):
    """
    Save genuine Nansen records.

    Missing metrics remain NULL.
    """

    saved = 0
    seen = set()

    for row in rows:

        if not isinstance(row, dict):
            continue

        wallet = normalize_wallet(
            row.get("trader_address")
        )

        if wallet is None or wallet in seen:
            continue

        seen.add(wallet)

        candidate = session.execute(
            select(TraderCandidate).where(
                TraderCandidate.wallet_address == wallet
            )
        ).scalar_one_or_none()

        if candidate is None:

            candidate = TraderCandidate(
                wallet_address=wallet,
                source=SOURCE,
                first_seen_at=observed_at,
                last_seen_at=observed_at,
            )

            session.add(candidate)
            session.flush()

        else:
            candidate.last_seen_at = observed_at

        label = row.get("trader_address_label")

        if isinstance(label, str):
            candidate.display_label = label[:255]

        positions = row.get("top_positions")

        if not isinstance(positions, list):
            positions = None

        snapshot = TraderMetricsSnapshot(
            trader_candidate_id=candidate.id,
            source=SOURCE,

            total_pnl_usd=decimal_or_none(
                row.get("total_pnl")
            ),

            realized_pnl_usd=decimal_or_none(
                row.get("realized_pnl_usd")
            ),

            unrealized_pnl_usd=decimal_or_none(
                row.get("unrealized_pnl_usd")
            ),

            roi=decimal_or_none(
                row.get("roi")
            ),

            volume_usd=decimal_or_none(
                row.get("volume_usd")
            ),

            total_trades=integer_or_none(
                row.get("total_trades")
            ),

            account_value_usd=decimal_or_none(
                row.get("account_value")
            ),

            drawdown=None,

            top_positions=positions,

            metrics_status=metric_status(row),

            observed_at=observed_at,
        )

        session.add(snapshot)

        saved += 1

    return saved


def fetch_leaderboard(api_key):
    """
    One Nansen request only.

    Never called automatically.
    """

    today = utc_now().date()

    start = today - timedelta(days=30)

    payload = {
        "date": {
            "from": start.isoformat(),
            "to": today.isoformat(),
        },

        "pagination": {
            "page": 1,
            "per_page": MAX_TRADERS_PER_REQUEST,
        },

        "premium_labels": False,

        "order_by": [
            {
                "field": "total_pnl",
                "direction": "DESC",
            }
        ],
    }

    request = Request(
        NANSEN_URL,

        data=json.dumps(payload).encode("utf-8"),

        headers={
            "apikey": api_key,
            "Content-Type": "application/json",
            "Accept": "application/json",
        },

        method="POST",
    )

    with urlopen(request, timeout=30) as response:

        if response.status != 200:
            raise RuntimeError(
                "Nansen leaderboard request failed"
            )

        body = response.read(2_000_001)

        if len(body) > 2_000_000:
            raise RuntimeError(
                "Nansen response too large"
            )

        result = json.loads(body)

    if not isinstance(result, dict):
        raise ValueError("Invalid Nansen response")

    rows = result.get("data")

    if not isinstance(rows, list):
        raise ValueError(
            "Nansen leaderboard data missing"
        )

    return rows


def run_discovery_once(
    engine,
    session_factory,
):
    """
    Explicit manual refresh only.

    Disabled unless configuration allows it.
    """

    if os.getenv(
        "ENABLE_NANSEN_DISCOVERY", "false"
    ).lower() != "true":

        return {
            "result": "DISABLED",
            "records_saved": 0,
        }

    api_key = os.getenv(
        "NANSEN_API_KEY", ""
    ).strip()

    if not api_key:
        return {
            "result": "NOT_CONFIGURED",
            "records_saved": 0,
        }

    try:
        expected_cost = int(
            os.getenv(
                "NANSEN_DISCOVERY_CREDITS_PER_CALL",
                "0",
            )
        )
    except ValueError:
        expected_cost = 0

    if (
        expected_cost <= 0
        or expected_cost > MAX_DAILY_CREDITS
    ):
        return {
            "result": "SKIPPED_BUDGET",
            "records_saved": 0,
        }

    lock_connection = engine.connect()

    acquired = False

    try:
        acquired = bool(
            lock_connection.execute(
                text(
                    "SELECT pg_try_advisory_lock(:key)"
                ),
                {"key": LOCK_KEY},
            ).scalar_one()
        )

        lock_connection.commit()

        if not acquired:
            return {
                "result": "SKIPPED_COOLDOWN",
                "records_saved": 0,
            }

        now = utc_now()

        cutoff = now - timedelta(
            hours=COOLDOWN_HOURS
        )

        with session_factory() as session:

            recent = session.execute(
                select(TraderDiscoveryRefresh)
                .where(
                    TraderDiscoveryRefresh.source
                    == SOURCE
                )
                .where(
                    TraderDiscoveryRefresh.started_at
                    >= cutoff
                )
                .where(
                    TraderDiscoveryRefresh.status.in_(
                        [
                            "RUNNING",
                            "SUCCESS",
                            "FAILED",
                        ]
                    )
                )
                .limit(1)
            ).scalar_one_or_none()

            if recent is not None:
                return {
                    "result": "SKIPPED_COOLDOWN",
                    "records_saved": 0,
                }

            refresh = TraderDiscoveryRefresh(
                source=SOURCE,
                status="RUNNING",
                started_at=now,
                records_received=0,
                records_saved=0,
                credits_used=None,
            )

            session.add(refresh)
            session.commit()

            refresh_id = refresh.id

        try:

            rows = fetch_leaderboard(api_key)

            with session_factory.begin() as session:

                saved = save_traders(
                    session,
                    rows,
                    utc_now(),
                )

                refresh = session.get(
                    TraderDiscoveryRefresh,
                    refresh_id,
                )

                refresh.status = "SUCCESS"

                refresh.records_received = len(rows)

                refresh.records_saved = saved

                # Actual billed credits are not measured.
                refresh.credits_used = None

                refresh.completed_at = utc_now()

            return {
                "result": "SUCCESS",
                "records_received": len(rows),
                "records_saved": saved,
                "credits_used": None,
            }

        except Exception as exc:

            with session_factory.begin() as session:

                refresh = session.get(
                    TraderDiscoveryRefresh,
                    refresh_id,
                )

                refresh.status = "FAILED"

                refresh.error_message = (
                    type(exc).__name__
                )

                refresh.completed_at = utc_now()

            return {
                "result": "FAILED",
                "error": type(exc).__name__,
                "records_saved": 0,
            }

    finally:

        if acquired:
            lock_connection.execute(
                text(
                    "SELECT pg_advisory_unlock(:key)"
                ),
                {"key": LOCK_KEY},
            )

            lock_connection.commit()

        lock_connection.close()
