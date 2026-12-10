"""
FomoCopy V1 - Guarded Trader Discovery (Top 100).

Nansen leaderboard ingestion into the PostgreSQL cache.

Data flow: NANSEN -> EXTERNAL BACKEND -> POSTGRESQL CACHE -> BASE44.
Base44 only reads the cache; no API route calls Nansen.

A refresh runs only when ALL hold:
- ENABLE_NANSEN_DISCOVERY=true and NANSEN_BUDGET_MANUALLY_CONFIRMED=true;
- NANSEN_DISCOVERY_CREDITS_PER_CALL declares the per-request cost;
- the refresh interval (30-60 minute target) has elapsed since the last
  attempt, from durable refresh records;
- the credits reserved in the last 24 hours plus this refresh's planned
  reservation stay within NANSEN_DISCOVERY_MAX_DAILY_CREDITS;
- the PostgreSQL advisory lock is free (one refresh at a time).

The scheduled worker (app.workers.trader_discovery_worker) only calls
run_discovery_once; every guard above still applies.

premium_labels is always false. Missing metrics stay NULL.

No trading.
No signing.
No order execution.
"""

import json
import math
import os
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from urllib.request import Request, urlopen

from sqlalchemy import select, text

from app.models.trader_candidate import TraderCandidate
from app.models.trader_discovery_refresh import TraderDiscoveryRefresh
from app.models.trader_metrics_snapshot import TraderMetricsSnapshot
from app.services.rate_limit_priority import NANSEN, NANSEN_DISCOVERY, get_limiter

NANSEN_URL = (
    "https://api.nansen.ai/api/v1/perp-leaderboard"
)

SOURCE = "nansen"

LOCK_KEY = 74021005

# Defaults; every value is overridable by environment and clamped.
DEFAULT_REFRESH_MINUTES = 60
MIN_REFRESH_MINUTES = 30
MAX_REFRESH_MINUTES = 24 * 60

TOP_TRADERS_LIMIT = 100
DEFAULT_PAGE_SIZE = 100

DEFAULT_MAX_DAILY_CREDITS = 10
MAX_DECLARED_CREDITS_PER_CALL = 1000

BUDGET_WINDOW = timedelta(hours=24)

TRIGGERS = frozenset({"MANUAL", "SCHEDULED"})

# Statuses that represent a real (or possibly real) Nansen attempt.
ATTEMPT_STATUSES = ("RUNNING", "SUCCESS", "FAILED")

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
        number = Decimal(str(value))

        if not number.is_finite():
            return None

        return number

    except (
        ValueError,
        TypeError,
        InvalidOperation,
    ):
        return None


def nonnegative_integer(value):
    number = decimal_or_none(value)

    if number is None:
        return None

    if number < 0:
        return None

    if number != int(number):
        return None

    result = int(number)

    if result > 2147483647:
        return None

    return result


def parse_rows(payload):
    if not isinstance(payload, dict):
        raise ValueError(
            "Invalid Nansen leaderboard payload"
        )

    rows = payload.get("data")

    if not isinstance(rows, list):
        raise ValueError(
            "Nansen leaderboard data missing"
        )

    return rows


def _bounded_int(environ, name, default, minimum, maximum):
    """Parse an integer setting; out-of-range values are clamped."""

    raw = environ.get(name)

    if raw is None or not str(raw).strip():
        return default

    try:
        value = int(str(raw).strip())
    except ValueError:
        return default

    return max(minimum, min(maximum, value))


def load_discovery_config(environ=None):
    """Read discovery settings without exposing the API key value."""

    environ = os.environ if environ is None else environ

    declared = str(
        environ.get("NANSEN_DISCOVERY_CREDITS_PER_CALL", "")
    ).strip()

    credits_per_call = None

    if declared.isdecimal():
        value = int(declared)

        if 0 < value <= MAX_DECLARED_CREDITS_PER_CALL:
            credits_per_call = value

    return {
        "enabled": str(
            environ.get("ENABLE_NANSEN_DISCOVERY", "false")
        ).lower() == "true",
        "budget_confirmed": str(
            environ.get("NANSEN_BUDGET_MANUALLY_CONFIRMED", "false")
        ).lower() == "true",
        "credits_per_call": credits_per_call,
        "max_daily_credits": _bounded_int(
            environ,
            "NANSEN_DISCOVERY_MAX_DAILY_CREDITS",
            DEFAULT_MAX_DAILY_CREDITS,
            0,
            1_000_000,
        ),
        "refresh_minutes": _bounded_int(
            environ,
            "NANSEN_DISCOVERY_REFRESH_MINUTES",
            DEFAULT_REFRESH_MINUTES,
            MIN_REFRESH_MINUTES,
            MAX_REFRESH_MINUTES,
        ),
        "max_traders": _bounded_int(
            environ,
            "NANSEN_DISCOVERY_MAX_TRADERS",
            TOP_TRADERS_LIMIT,
            1,
            TOP_TRADERS_LIMIT,
        ),
        "page_size": _bounded_int(
            environ,
            "NANSEN_DISCOVERY_PAGE_SIZE",
            DEFAULT_PAGE_SIZE,
            1,
            TOP_TRADERS_LIMIT,
        ),
        "api_key_configured": bool(
            str(environ.get("NANSEN_API_KEY", "")).strip()
        ),
    }


def planned_pages(config):
    """Upper bound of page requests for one refresh."""

    return math.ceil(config["max_traders"] / config["page_size"])


def is_last_page(payload, rows, per_page):
    """Stop paginating when the API says so or returns a short page."""

    pagination = payload.get("pagination") if isinstance(payload, dict) else None

    if isinstance(pagination, dict):
        flag = pagination.get("is_last_page")

        if isinstance(flag, bool):
            return flag

    return len(rows) < per_page


def fetch_leaderboard_page(api_key, page, per_page):
    """
    Execute exactly one leaderboard page request.

    Called only by run_discovery_once after every guard has passed.
    Returns (rows, last_page).
    """

    today = utc_now().date()

    start = today - timedelta(days=30)

    payload = {
        "date": {
            "from": start.isoformat(),
            "to": today.isoformat(),
        },

        "pagination": {
            "page": page,
            "per_page": per_page,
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

    with urlopen(
        request,
        timeout=30,
    ) as response:

        if response.status != 200:
            raise RuntimeError(
                "Nansen leaderboard request failed"
            )

        body = response.read(2_000_001)

        if len(body) > 2_000_000:
            raise ValueError(
                "Nansen response too large"
            )

        result = json.loads(body)

    rows = parse_rows(result)

    return rows, is_last_page(result, rows, per_page)


def fetch_top_traders(api_key, config, page_reader=None):
    """
    Collect up to config["max_traders"] rows, one page at a time.

    Pagination stops at the API's last page, at a short page, or at the
    planned page bound, whichever comes first. Returns (rows, pages).
    """

    page_reader = page_reader or fetch_leaderboard_page

    rows = []
    pages = 0

    for page in range(1, planned_pages(config) + 1):

        page_rows, last = page_reader(
            api_key,
            page,
            config["page_size"],
        )

        pages += 1
        rows.extend(page_rows)

        if last or len(rows) >= config["max_traders"]:
            break

    return rows[: config["max_traders"]], pages


def save_traders(
    session,
    rows,
    observed_at,
):
    """
    Save genuine Nansen trader records.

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

        if wallet is None:
            continue

        if wallet in seen:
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

        label = row.get(
            "trader_address_label"
        )

        if isinstance(label, str):
            candidate.display_label = label[:255]

        metrics = {
            "total_pnl_usd": decimal_or_none(
                row.get("total_pnl")
            ),

            "realized_pnl_usd": decimal_or_none(
                row.get("realized_pnl_usd")
            ),

            "unrealized_pnl_usd": decimal_or_none(
                row.get("unrealized_pnl_usd")
            ),

            "roi": decimal_or_none(
                row.get("roi")
            ),

            "volume_usd": decimal_or_none(
                row.get("volume_usd")
            ),

            "total_trades": nonnegative_integer(
                row.get("total_trades")
            ),

            "account_value_usd": decimal_or_none(
                row.get("account_value")
            ),
        }

        if (
            metrics["account_value_usd"] is not None
            and metrics["account_value_usd"] < 0
        ):
            metrics["account_value_usd"] = None

        available = sum(
            value is not None
            for value in metrics.values()
        )

        if available == 0:
            metrics_status = "UNAVAILABLE"

        elif available == len(metrics):
            metrics_status = "AVAILABLE"

        else:
            metrics_status = "PARTIAL"

        positions = row.get("top_positions")

        if not isinstance(positions, list):
            positions = None

        snapshot = TraderMetricsSnapshot(
            trader_candidate_id=candidate.id,
            source=SOURCE,
            **metrics,
            drawdown=None,
            top_positions=positions,
            metrics_status=metrics_status,
            observed_at=observed_at,
        )

        session.add(snapshot)

        saved += 1

    return saved


def credits_reserved_since(session, cutoff, credits_per_call):
    """Credits reserved by Nansen attempts that started after cutoff.

    Attempts recorded before budget accounting existed (credits_reserved
    NULL) count as one request at the declared cost.
    """

    rows = session.execute(
        select(
            TraderDiscoveryRefresh.credits_reserved,
        )
        .where(TraderDiscoveryRefresh.source == SOURCE)
        .where(TraderDiscoveryRefresh.started_at >= cutoff)
        .where(
            TraderDiscoveryRefresh.status.in_(ATTEMPT_STATUSES)
        )
    ).scalars().all()

    return sum(
        credits_per_call if value is None else value
        for value in rows
    )


def run_discovery_once(
    engine,
    session_factory,
    *,
    trigger="MANUAL",
    environ=None,
    page_reader=None,
    now=None,
):
    """
    One guarded Nansen refresh of the Top 100 cache.

    Disabled by default. Every guard is evaluated from configuration and
    durable refresh records before any HTTP request. Skips are returned,
    not persisted, so a frequent scheduler tick cannot flood the table.
    """

    if trigger not in TRIGGERS:
        raise ValueError("Invalid discovery trigger")

    environ = os.environ if environ is None else environ
    config = load_discovery_config(environ)

    if not config["enabled"]:
        return {
            "result": "DISABLED",
            "records_saved": 0,
        }

    if not config["budget_confirmed"]:
        return {
            "result": "SKIPPED_BUDGET",
            "reason": (
                "Manual account-wide usage "
                "confirmation required"
            ),
            "records_saved": 0,
        }

    if config["credits_per_call"] is None:
        return {
            "result": "SKIPPED_BUDGET",
            "reason": (
                "NANSEN_DISCOVERY_CREDITS_PER_CALL must "
                "declare a positive per-request cost"
            ),
            "records_saved": 0,
        }

    pages_planned = planned_pages(config)
    reservation = pages_planned * config["credits_per_call"]

    if reservation > config["max_daily_credits"]:
        return {
            "result": "SKIPPED_BUDGET",
            "reason": "One refresh exceeds the daily credit budget",
            "credits_required": reservation,
            "max_daily_credits": config["max_daily_credits"],
            "records_saved": 0,
        }

    api_key = str(
        environ.get("NANSEN_API_KEY", "")
    ).strip()

    if not api_key:
        return {
            "result": "NOT_CONFIGURED",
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
                "reason": "Concurrent refresh",
                "records_saved": 0,
            }

        started = now or utc_now()

        with session_factory.begin() as session:

            interval_cutoff = started - timedelta(
                minutes=config["refresh_minutes"]
            )

            recent = session.execute(
                select(TraderDiscoveryRefresh.id)
                .where(
                    TraderDiscoveryRefresh.source
                    == SOURCE
                )
                .where(
                    TraderDiscoveryRefresh.started_at
                    >= interval_cutoff
                )
                .where(
                    TraderDiscoveryRefresh.status.in_(
                        ATTEMPT_STATUSES
                    )
                )
                .limit(1)
            ).first()

            if recent is not None:
                return {
                    "result": "SKIPPED_COOLDOWN",
                    "refresh_minutes": config["refresh_minutes"],
                    "records_saved": 0,
                }

            used = credits_reserved_since(
                session,
                started - BUDGET_WINDOW,
                config["credits_per_call"],
            )

            if used + reservation > config["max_daily_credits"]:
                return {
                    "result": "SKIPPED_BUDGET",
                    "reason": "Daily credit budget reached",
                    "credits_reserved_24h": used,
                    "credits_required": reservation,
                    "max_daily_credits": config["max_daily_credits"],
                    "records_saved": 0,
                }

            # Shared provider rate-limit policy (P3). The credit budget
            # above is unchanged; this only adds request admission, and
            # fails closed when no Nansen request limit is declared.
            admission = get_limiter(NANSEN, environ).try_acquire(
                NANSEN_DISCOVERY, pages_planned
            )

            if not admission.allowed:
                return {
                    "result": "SKIPPED_RATE_LIMIT",
                    "reason": admission.reason,
                    "priority": admission.priority,
                    "records_saved": 0,
                }

            # Reserve the attempt and its credits before any HTTP call.
            # This also protects against process restarts.

            refresh = TraderDiscoveryRefresh(
                source=SOURCE,
                status="RUNNING",
                trigger=trigger,
                started_at=started,
                records_received=0,
                records_saved=0,
                pages_requested=0,
                credits_reserved=reservation,
                credits_used=None,
            )

            session.add(refresh)
            session.flush()

            refresh_id = refresh.id

        pages = 0

        try:
            rows, pages = fetch_top_traders(
                api_key,
                config,
                page_reader=page_reader,
            )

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

                refresh.pages_requested = pages

                # Actual billed credits are not measured.
                refresh.credits_used = None

                refresh.completed_at = utc_now()

            return {
                "result": "SUCCESS",
                "trigger": trigger,
                "records_received": len(rows),
                "records_saved": saved,
                "pages_requested": pages,
                "credits_reserved": reservation,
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
            try:
                lock_connection.execute(
                    text(
                        "SELECT pg_advisory_unlock(:key)"
                    ),
                    {"key": LOCK_KEY},
                )

                lock_connection.commit()

            finally:
                lock_connection.close()

        else:
            lock_connection.close()
