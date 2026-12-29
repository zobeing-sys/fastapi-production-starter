"""
FomoCopy V1 - shared provider rate-limit priority policy.

Priorities (lower number wins):

    P0  current-state confirmation, reconciliation, recovery
    P1  source monitoring, watchlist subscriptions (and clock checks)
    P2  market data, Asset Risk refresh
    P3  Nansen discovery, charts and analytics (and anything unclassified)

Policy:

- Provider limits are never invented. Budgets are declared by the operator
  and missing, invalid or unverifiable budgets DENY every request (fail
  closed); execution readiness then reports BLOCKED_RATE_LIMIT.
- Hyperliquid (/info): the budget is in documented REST WEIGHT units per
  minute (HYPERLIQUID_INFO_MAX_WEIGHT_PER_MINUTE, at most the documented
  1200 per IP; 600 recommended for the personal MVP). Each request
  reserves its documented weight in a durable PostgreSQL ledger shared by
  every process. Response-size-dependent endpoints (userFillsByTime)
  reserve their worst case first and settle to the documented weight of
  the actual response. Admission is serialized by an advisory lock and
  uses the database clock. A store or database failure denies.
- Nansen discovery: request budget NANSEN_MAX_REQUESTS_PER_MINUTE through an
  in-process limiter (only the single discovery worker calls Nansen data
  endpoints).
- Capacity is protected for P0 with priority ceilings: within one window a
  priority may only consume up to its share of the budget (P0 100 %,
  P1 75 %, P2 50 %, P3 25 %), so the last quarter stays available to P0.
- Anti-starvation: while recovery is active (a signal subject is in a
  loss / recovery state) or P0 was denied within the current window, P2
  and P3 are paused entirely.
- A provider throttle response (HTTP 429) pauses every priority in every
  process until the provider's Retry-After (or one full window when it
  gives none).
- Nansen credit budgets (app.services.trader_discovery) are unchanged.

OBSERVATION ONLY. NO TRADING.
"""

from __future__ import annotations

import json
import logging
import math
import os
import threading
import time
from collections import deque
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import text

LOG = logging.getLogger("fomocopy.rate_limit")

P0, P1, P2, P3 = 0, 1, 2, 3
PRIORITY_NAMES = {P0: "P0", P1: "P1", P2: "P2", P3: "P3"}
PRIORITY_CEILINGS = {P0: 1.0, P1: 0.75, P2: 0.5, P3: 0.25}

# Work classes and their priority.
CURRENT_STATE_CONFIRMATION = "CURRENT_STATE_CONFIRMATION"
RECONCILIATION = "RECONCILIATION"
RECOVERY = "RECOVERY"
SOURCE_MONITORING = "SOURCE_MONITORING"
WATCHLIST_SUBSCRIPTION = "WATCHLIST_SUBSCRIPTION"
CLOCK_HEALTH = "CLOCK_HEALTH"
MARKET_DATA = "MARKET_DATA"
ASSET_RISK_REFRESH = "ASSET_RISK_REFRESH"
NANSEN_DISCOVERY = "NANSEN_DISCOVERY"
TRADER_SELECTION = "TRADER_SELECTION"
TRADER_SELECTION_FILLS = "TRADER_SELECTION_FILLS"
CHARTS_ANALYTICS = "CHARTS_ANALYTICS"
UNCLASSIFIED = "UNCLASSIFIED"

WORK_CLASS_PRIORITY = {
    CURRENT_STATE_CONFIRMATION: P0,
    RECONCILIATION: P0,
    RECOVERY: P0,
    SOURCE_MONITORING: P1,
    WATCHLIST_SUBSCRIPTION: P1,
    CLOCK_HEALTH: P1,
    MARKET_DATA: P2,
    ASSET_RISK_REFRESH: P2,
    # One fills page reserves 120 of weight, more than the P3 ceiling leaves
    # beside the monitoring baseline; only traders whose portfolio already
    # passes reach this step, a few a day.
    TRADER_SELECTION_FILLS: P2,
    NANSEN_DISCOVERY: P3,
    TRADER_SELECTION: P3,
    CHARTS_ANALYTICS: P3,
    UNCLASSIFIED: P3,
}

# Work classes held under a lower ceiling than their priority allows. The
# selection's fills pages (120 each) run at P2 but stop at 40 % of the window,
# so the asset-risk refresh (P2, 20 a request) always keeps room above them.
WORK_CLASS_CEILINGS = {TRADER_SELECTION_FILLS: 0.4}


def admission_ceiling(budget: int, work_class: str, priority: int) -> int:
    share = min(PRIORITY_CEILINGS[priority],
                WORK_CLASS_CEILINGS.get(work_class, 1.0))
    return max(1, math.floor(budget * share))


HYPERLIQUID_INFO = "hyperliquid_info"
NANSEN = "nansen"
PROVIDERS = (HYPERLIQUID_INFO, NANSEN)
WINDOW_SECONDS = 60
MAX_DECLARED_REQUESTS_PER_MINUTE = 100_000
STATUS_STALE_SECONDS = 120

_CURRENT_WORK_CLASS: ContextVar[str] = ContextVar(
    "fomocopy_rate_limit_work_class", default=UNCLASSIFIED
)


class RateLimitDenied(RuntimeError):
    """A provider request was not admitted by the shared priority policy."""

    def __init__(self, provider: str, work_class: str, reason: str,
                 retry_after_seconds: float | None = None):
        super().__init__(f"{provider} request denied for {work_class}: {reason}")
        self.provider = provider
        self.work_class = work_class
        self.reason = reason
        self.retry_after_seconds = retry_after_seconds


@dataclass(frozen=True)
class Admission:
    allowed: bool
    provider: str
    work_class: str
    priority: str
    reason: str
    reservation_id: int | None = None
    reserved_weight: int | None = None
    retry_after_seconds: float | None = None


def declared_limit(provider: str, environ: dict | None = None) -> int | None:
    env = os.environ if environ is None else environ
    raw = env.get(f"{provider.upper()}_MAX_REQUESTS_PER_MINUTE")
    if raw is None or not str(raw).strip():
        return None
    try:
        value = int(str(raw).strip())
    except ValueError:
        LOG.warning("Ignoring invalid declared rate limit for %s", provider)
        return None
    if not 0 < value <= MAX_DECLARED_REQUESTS_PER_MINUTE:
        LOG.warning("Ignoring out-of-range declared rate limit for %s", provider)
        return None
    return value


class ProviderRateLimiter:
    def __init__(
        self,
        provider: str,
        max_requests_per_window: int | None,
        *,
        window_seconds: int = WINDOW_SECONDS,
        clock=time.monotonic,
    ):
        self.provider = provider
        self.limit = max_requests_per_window
        self.window = window_seconds
        self._clock = clock
        self._lock = threading.Lock()
        self._events: deque[tuple[float, int, int]] = deque()
        self._recovery_active = False
        self._throttled_until: float | None = None
        self._last_p0_denied: float | None = None
        self._denied = {name: 0 for name in PRIORITY_NAMES.values()}

    def _prune(self, now: float) -> None:
        while self._events and now - self._events[0][0] >= self.window:
            self._events.popleft()

    def set_recovery_active(self, active: bool) -> None:
        with self._lock:
            self._recovery_active = bool(active)

    def note_throttle(self, retry_after_seconds: float | None = None) -> None:
        wait = retry_after_seconds if retry_after_seconds and retry_after_seconds > 0 \
            else self.window
        with self._lock:
            self._throttled_until = self._clock() + wait

    def try_acquire(self, work_class: str, cost: int = 1) -> Admission:
        priority = WORK_CLASS_PRIORITY.get(work_class, P3)
        name = PRIORITY_NAMES[priority]
        with self._lock:
            now = self._clock()
            self._prune(now)

            def deny(reason: str) -> Admission:
                self._denied[name] += 1
                if priority == P0:
                    self._last_p0_denied = now
                return Admission(False, self.provider, work_class, name, reason)

            if self.limit is None:
                return deny("limit_unknown_fail_closed")
            if cost <= 0 or cost > self.limit:
                return deny("invalid_cost")
            if self._throttled_until is not None and now < self._throttled_until:
                return deny("provider_throttled")
            p0_recent = (
                self._last_p0_denied is not None
                and now - self._last_p0_denied < self.window
            )
            if priority >= P2 and (self._recovery_active or p0_recent):
                return deny("paused_for_recovery")
            ceiling = admission_ceiling(self.limit, work_class, priority)
            used = sum(c for _, c, _ in self._events)
            if used + cost > ceiling:
                return deny("priority_ceiling_reached")
            self._events.append((now, cost, priority))
            return Admission(True, self.provider, work_class, name, "admitted")

    def snapshot(self) -> dict:
        with self._lock:
            now = self._clock()
            self._prune(now)
            used_by = {name: 0 for name in PRIORITY_NAMES.values()}
            for _, cost, priority in self._events:
                used_by[PRIORITY_NAMES[priority]] += cost
            throttled = (
                self._throttled_until - now
                if self._throttled_until is not None and now < self._throttled_until
                else None
            )
            p0_age = (
                now - self._last_p0_denied if self._last_p0_denied is not None else None
            )
            return {
                "provider": self.provider,
                "limit_known": self.limit is not None,
                "max_requests_per_window": self.limit,
                "window_seconds": self.window,
                "used_in_window": sum(used_by.values()),
                "used_by_priority": used_by,
                "denied_by_priority": dict(self._denied),
                "recovery_active": self._recovery_active,
                "throttled_for_seconds": throttled,
                "last_p0_denied_seconds_ago": p0_age,
            }


_REGISTRY: dict[str, ProviderRateLimiter] = {}
_REGISTRY_LOCK = threading.Lock()


def get_limiter(provider: str, environ: dict | None = None) -> ProviderRateLimiter:
    """Process-wide limiter; the declared limit is re-read on every call so a
    removed or changed declaration takes effect immediately."""
    limit = declared_limit(provider, environ)
    with _REGISTRY_LOCK:
        limiter = _REGISTRY.get(provider)
        if limiter is None:
            limiter = ProviderRateLimiter(provider, limit)
            _REGISTRY[provider] = limiter
        elif limiter.limit != limit:
            with limiter._lock:
                limiter.limit = limit
        return limiter


def reset_rate_limiters() -> None:
    """Drop all in-process limiters (tests, configuration reload)."""
    with _REGISTRY_LOCK:
        _REGISTRY.clear()


@contextmanager
def request_priority(work_class: str):
    """Classify every provider request made inside this block."""
    if work_class not in WORK_CLASS_PRIORITY:
        raise ValueError(f"Unknown work class: {work_class}")
    token = _CURRENT_WORK_CLASS.set(work_class)
    try:
        yield
    finally:
        _CURRENT_WORK_CLASS.reset(token)


def current_work_class() -> str:
    return _CURRENT_WORK_CLASS.get()


def admit(provider: str, *, cost: int = 1, work_class: str | None = None,
          environ: dict | None = None) -> Admission:
    """Admit one request through an in-process limiter (Nansen discovery).

    Hyperliquid requests use the durable, cross-process weight budget
    instead (admit_hyperliquid_info).
    """
    work_class = work_class or current_work_class()
    admission = get_limiter(provider, environ).try_acquire(work_class, cost)
    if not admission.allowed:
        LOG.warning("Rate limit denied provider=%s class=%s priority=%s reason=%s",
                    provider, work_class, admission.priority, admission.reason)
        raise RateLimitDenied(provider, work_class, admission.reason)
    return admission


# ---------------------------------------------------------------------------
# Hyperliquid documented REST weights
# ---------------------------------------------------------------------------
#
# Source: Hyperliquid docs, "Rate limits and user limits"
# (hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/
#  rate-limits-and-user-limits):
#   - "REST requests share an aggregated weight limit of 1200 per minute"
#     (per IP).
#   - info requests l2Book, allMids, clearinghouseState, orderStatus,
#     spotClearinghouseState, exchangeStatus have weight 2.
#   - userRole has weight 60.
#   - "All other documented info requests have weight 20."
#   - recentTrades, historicalOrders, userFills, userFillsByTime,
#     fundingHistory, userFunding, nonUserFundingUpdates, twapHistory,
#     userTwapSliceFills, userTwapSliceFillsByTime, delegatorHistory,
#     delegatorRewards and validatorStats have "an additional rate limit
#     weight per 20 items returned in the response"; candleSnapshot per 60.
#
# The docs do not print the size of that additional weight. It is read as
# one weight unit per started batch (rounded UP, so a partial batch is
# charged in full) and is configurable through
# HYPERLIQUID_INFO_WEIGHT_PER_ITEM_BATCH (integer 1-20) if Hyperliquid ever
# documents a different value. Nothing here is a provider limit beyond the
# documented 1200; the operator budget must be at or below it.

HYPERLIQUID_DOCUMENTED_WEIGHT_PER_MINUTE = 1200
HYPERLIQUID_BUDGET_ENV = "HYPERLIQUID_INFO_MAX_WEIGHT_PER_MINUTE"
HYPERLIQUID_ITEM_BATCH_ENV = "HYPERLIQUID_INFO_WEIGHT_PER_ITEM_BATCH"
RECOMMENDED_HYPERLIQUID_WEIGHT_BUDGET = 600  # 50 % of the documented limit

HYPERLIQUID_WEIGHT_2 = frozenset({
    "l2Book", "allMids", "clearinghouseState", "orderStatus",
    "spotClearinghouseState", "exchangeStatus",
})
HYPERLIQUID_WEIGHT_60 = frozenset({"userRole"})
HYPERLIQUID_DEFAULT_WEIGHT = 20
HYPERLIQUID_ITEM_WEIGHTED = {
    name: 20 for name in (
        "recentTrades", "historicalOrders", "userFills", "userFillsByTime",
        "fundingHistory", "userFunding", "nonUserFundingUpdates",
        "twapHistory", "userTwapSliceFills", "userTwapSliceFillsByTime",
        "delegatorHistory", "delegatorRewards", "validatorStats",
    )
}
HYPERLIQUID_ITEM_WEIGHTED["candleSnapshot"] = 60
# Largest response the code accepts per item-weighted request type. The
# reservation charges this worst case BEFORE the request is sent, so a
# large response can never push the window over budget. Types without a
# known bound are refused (fail closed). Bounds are Hyperliquid's documented
# page sizes: userFillsByTime 2000 fills, candleSnapshot 5000 candles,
# fundingHistory and userFunding 500 rows per response.
HYPERLIQUID_MAX_ITEMS = {"userFillsByTime": 2000, "candleSnapshot": 5000,
                         "fundingHistory": 500, "userFunding": 500}


@dataclass(frozen=True)
class RequestWeight:
    request_type: str
    base_weight: int
    items_per_batch: int | None
    max_items: int | None
    batch_weight: int

    @property
    def reserve_weight(self) -> int:
        """Weight reserved before the request (worst case)."""
        if self.items_per_batch is None:
            return self.base_weight
        return self.base_weight + self.batch_weight * math.ceil(
            self.max_items / self.items_per_batch
        )

    def settled_weight(self, items: int | None) -> int:
        """Weight actually charged once the response size is known."""
        if self.items_per_batch is None:
            return self.base_weight
        if items is None:
            return self.reserve_weight  # unknown size: keep the worst case
        return self.base_weight + self.batch_weight * math.ceil(
            max(0, items) / self.items_per_batch
        )


def _item_batch_weight(environ: dict | None = None) -> int:
    env = os.environ if environ is None else environ
    raw = env.get(HYPERLIQUID_ITEM_BATCH_ENV)
    if raw is None or not str(raw).strip():
        return 1
    try:
        value = int(str(raw).strip())
    except ValueError:
        return 1
    return value if 1 <= value <= 20 else 1


def hyperliquid_request_weight(
    request_body: dict, environ: dict | None = None
) -> RequestWeight:
    """Documented weight of one Hyperliquid info request.

    Raises ValueError for an unknown request type or an item-weighted type
    without a known response bound (the caller must fail closed).
    """
    request_type = request_body.get("type") if isinstance(request_body, dict) else None
    if not isinstance(request_type, str) or not request_type:
        raise ValueError("Hyperliquid info request has no type")
    batch_weight = _item_batch_weight(environ)
    if request_type in HYPERLIQUID_ITEM_WEIGHTED:
        if request_type not in HYPERLIQUID_MAX_ITEMS:
            raise ValueError(f"No response bound for {request_type}")
        return RequestWeight(request_type, HYPERLIQUID_DEFAULT_WEIGHT,
                             HYPERLIQUID_ITEM_WEIGHTED[request_type],
                             HYPERLIQUID_MAX_ITEMS[request_type], batch_weight)
    if request_type in HYPERLIQUID_WEIGHT_2:
        base = 2
    elif request_type in HYPERLIQUID_WEIGHT_60:
        base = 60
    else:
        base = HYPERLIQUID_DEFAULT_WEIGHT
    return RequestWeight(request_type, base, None, None, batch_weight)


def declared_hyperliquid_budget(environ: dict | None = None) -> int | None:
    """Operator weight budget per minute; None (fail closed) when missing,
    invalid, or above the documented 1200 per-IP limit."""
    env = os.environ if environ is None else environ
    raw = env.get(HYPERLIQUID_BUDGET_ENV)
    if raw is None or not str(raw).strip():
        return None
    try:
        value = int(str(raw).strip())
    except ValueError:
        LOG.warning("Ignoring invalid %s", HYPERLIQUID_BUDGET_ENV)
        return None
    if not 0 < value <= HYPERLIQUID_DOCUMENTED_WEIGHT_PER_MINUTE:
        LOG.warning("%s must be 1..%d", HYPERLIQUID_BUDGET_ENV,
                    HYPERLIQUID_DOCUMENTED_WEIGHT_PER_MINUTE)
        return None
    return value


# ---------------------------------------------------------------------------
# Durable, cross-process budget (PostgreSQL)
# ---------------------------------------------------------------------------

_STORE = {"engine": None, "producer": "unconfigured"}
LEDGER_RETENTION = timedelta(minutes=15)


def configure_rate_limit_store(engine, *, producer: str) -> None:
    """Bind the durable budget to a database engine (one per process)."""
    _STORE["engine"] = engine
    _STORE["producer"] = producer


def rate_limit_store_engine():
    return _STORE["engine"]


class DurableRateLimiter:
    """Priority admission against a budget shared by every process.

    Each admission runs in its own short transaction serialized by a
    provider advisory lock and uses the database clock, so concurrent
    workers can never overspend the window. Any database error, a missing
    store or a missing budget denies the request (fail closed).
    """

    def __init__(self, engine, provider: str, budget: int | None, *,
                 unit: str = "WEIGHT", window_seconds: int = WINDOW_SECONDS,
                 producer: str = "unknown"):
        self.engine = engine
        self.provider = provider
        self.budget = budget
        self.unit = unit
        self.window = window_seconds
        self.producer = producer

    # -- helpers --------------------------------------------------------
    def _lock(self, connection) -> None:
        connection.execute(text(
            "SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"
        ), {"key": f"fomocopy_rate_limit:{self.provider}"})

    def _ensure_status(self, connection) -> None:
        connection.execute(text("""
            INSERT INTO provider_rate_limit_status
                (provider, limit_known, budget_per_window, budget_unit,
                 window_seconds, used_in_window, recovery_active, producer,
                 updated_at)
            VALUES (:provider, :known, :budget, :unit, :window, 0, false,
                    :producer, clock_timestamp())
            ON CONFLICT (provider) DO NOTHING
        """), {"provider": self.provider, "known": self.budget is not None,
               "budget": self.budget, "unit": self.unit, "window": self.window,
               "producer": self.producer})

    def _record_denial(self, connection, priority: int) -> None:
        name = PRIORITY_NAMES[priority]
        connection.execute(text("""
            UPDATE provider_rate_limit_status SET
                denied_by_priority = jsonb_set(
                    denied_by_priority, ARRAY[CAST(:name AS text)],
                    to_jsonb(COALESCE(
                        CAST(denied_by_priority ->> :name AS integer), 0) + 1)),
                last_p0_denied_at = CASE WHEN :p0 THEN clock_timestamp()
                                         ELSE last_p0_denied_at END
            WHERE provider = :provider
        """), {"name": name, "p0": priority == P0, "provider": self.provider})

    # -- admission ------------------------------------------------------
    def try_acquire(self, work_class: str, weight: int,
                    request_type: str = "unknown") -> Admission:
        priority = WORK_CLASS_PRIORITY.get(work_class, P3)
        name = PRIORITY_NAMES[priority]

        def result(allowed, reason, reservation=None, retry=None):
            return Admission(allowed, self.provider, work_class, name, reason,
                             reservation, weight if allowed else None, retry)

        if self.engine is None:
            return result(False, "budget_store_unavailable_fail_closed")
        try:
            with self.engine.begin() as connection:
                self._lock(connection)
                self._ensure_status(connection)
                now = connection.execute(text("SELECT clock_timestamp()")).scalar_one()
                status = connection.execute(text("""
                    SELECT throttled_until, last_p0_denied_at, recovery_active
                    FROM provider_rate_limit_status WHERE provider = :provider
                    FOR UPDATE
                """), {"provider": self.provider}).mappings().one()
                if self.budget is None:
                    self._record_denial(connection, priority)
                    return result(False, "limit_unknown_fail_closed")
                if weight <= 0 or weight > self.budget:
                    self._record_denial(connection, priority)
                    return result(False, "invalid_cost")
                throttled = status["throttled_until"]
                if throttled is not None and throttled > now:
                    self._record_denial(connection, priority)
                    return result(False, "provider_throttled",
                                  retry=(throttled - now).total_seconds())
                p0_denied = status["last_p0_denied_at"]
                p0_recent = p0_denied is not None and (
                    (now - p0_denied).total_seconds() < self.window
                )
                if priority >= P2 and (status["recovery_active"] or p0_recent):
                    self._record_denial(connection, priority)
                    return result(False, "paused_for_recovery")
                connection.execute(text("""
                    DELETE FROM provider_rate_limit_ledger
                    WHERE provider = :provider AND consumed_at < :cutoff
                """), {"provider": self.provider, "cutoff": now - LEDGER_RETENTION})
                used = connection.execute(text("""
                    SELECT COALESCE(sum(weight), 0) FROM provider_rate_limit_ledger
                    WHERE provider = :provider
                      AND consumed_at > :start
                """), {"provider": self.provider,
                       "start": now - timedelta(seconds=self.window)}).scalar_one()
                ceiling = admission_ceiling(self.budget, work_class, priority)
                if used + weight > ceiling:
                    self._record_denial(connection, priority)
                    return result(False, "priority_ceiling_reached")
                reservation = connection.execute(text("""
                    INSERT INTO provider_rate_limit_ledger
                        (provider, priority, work_class, request_type,
                         reserved_weight, weight, producer, consumed_at)
                    VALUES (:provider, :priority, :work_class, :request_type,
                            :weight, :weight, :producer, :now)
                    RETURNING id
                """), {"provider": self.provider, "priority": priority,
                       "work_class": work_class, "request_type": request_type,
                       "weight": weight, "producer": self.producer,
                       "now": now}).scalar_one()
                return result(True, "admitted", reservation)
        except Exception as exc:
            LOG.warning("Rate limit store unavailable: %s", type(exc).__name__)
            return result(False, "budget_unavailable_fail_closed")

    def settle(self, reservation_id: int, weight: int, items: int | None) -> None:
        """Replace the reservation with the documented settled weight.

        Never lowers below the base weight: the request was sent. Errors
        keep the (larger) reservation, which is the conservative outcome.
        """
        try:
            with self.engine.begin() as connection:
                connection.execute(text("""
                    UPDATE provider_rate_limit_ledger
                    SET weight = :weight, items = :items, settled = true
                    WHERE id = :id
                """), {"weight": weight, "items": items, "id": reservation_id})
        except Exception as exc:
            LOG.warning("Could not settle rate-limit reservation: %s",
                        type(exc).__name__)

    def note_throttle(self, retry_after_seconds: float | None) -> None:
        """Provider 429: pause every priority in every process."""
        wait = retry_after_seconds if retry_after_seconds and retry_after_seconds > 0 \
            else self.window
        try:
            with self.engine.begin() as connection:
                self._lock(connection)
                self._ensure_status(connection)
                connection.execute(text("""
                    UPDATE provider_rate_limit_status SET
                        throttled_until = GREATEST(
                            COALESCE(throttled_until, clock_timestamp()),
                            clock_timestamp() + make_interval(secs => :wait))
                    WHERE provider = :provider
                """), {"wait": float(wait), "provider": self.provider})
        except Exception as exc:
            LOG.warning("Could not persist provider throttle: %s",
                        type(exc).__name__)

    def set_recovery_active(self, active: bool) -> None:
        with self.engine.begin() as connection:
            self._ensure_status(connection)
            connection.execute(text("""
                UPDATE provider_rate_limit_status SET recovery_active = :active
                WHERE provider = :provider
            """), {"active": bool(active), "provider": self.provider})


def hyperliquid_limiter(environ: dict | None = None) -> DurableRateLimiter:
    return DurableRateLimiter(
        _STORE["engine"], HYPERLIQUID_INFO, declared_hyperliquid_budget(environ),
        unit="WEIGHT", producer=_STORE["producer"],
    )


@dataclass(frozen=True)
class HyperliquidReservation:
    limiter: DurableRateLimiter
    admission: Admission
    weight: RequestWeight


def admit_hyperliquid_info(request_body: dict) -> HyperliquidReservation:
    """Reserve the documented weight of one Hyperliquid info request in the
    shared durable budget, or raise RateLimitDenied (fail closed)."""
    work_class = current_work_class()
    limiter = hyperliquid_limiter()
    try:
        weight = hyperliquid_request_weight(request_body)
    except ValueError as exc:
        LOG.warning("Rate limit denied provider=%s class=%s reason=%s",
                    HYPERLIQUID_INFO, work_class, f"unknown_weight:{exc}")
        raise RateLimitDenied(HYPERLIQUID_INFO, work_class,
                              f"unknown_weight_fail_closed:{exc}") from exc
    admission = limiter.try_acquire(work_class, weight.reserve_weight,
                                    weight.request_type)
    if not admission.allowed:
        LOG.warning("Rate limit denied provider=%s class=%s priority=%s reason=%s",
                    HYPERLIQUID_INFO, work_class, admission.priority,
                    admission.reason)
        raise RateLimitDenied(HYPERLIQUID_INFO, work_class, admission.reason,
                              admission.retry_after_seconds)
    return HyperliquidReservation(limiter, admission, weight)


def settle_hyperliquid_info(reservation: HyperliquidReservation, payload) -> int:
    """Charge the response-size-dependent weight once the response is in."""
    items = None
    if reservation.weight.items_per_batch is not None:
        items = len(payload) if isinstance(payload, list) else None
    weight = reservation.weight.settled_weight(items)
    reservation.limiter.settle(reservation.admission.reservation_id, weight, items)
    return weight


def settle_hyperliquid_failure(reservation: HyperliquidReservation) -> None:
    """No usable response: the provider may still have served (and charged)
    a full response, so the worst-case reservation is kept."""
    reservation.limiter.settle(
        reservation.admission.reservation_id,
        reservation.weight.settled_weight(None), None,
    )


# ---------------------------------------------------------------------------
# Persistence and evidence
# ---------------------------------------------------------------------------


def _used_by_priority(connection, provider: str, window: int) -> dict[str, int]:
    rows = connection.execute(text("""
        SELECT priority, COALESCE(sum(weight), 0) AS used
        FROM provider_rate_limit_ledger
        WHERE provider = :provider
          AND consumed_at > clock_timestamp() - make_interval(secs => :window)
        GROUP BY priority
    """), {"provider": provider, "window": window}).all()
    used = {name: 0 for name in PRIORITY_NAMES.values()}
    for priority, value in rows:
        used[PRIORITY_NAMES[int(priority)]] = int(value)
    return used


def persist_rate_limit_status(
    connection, provider: str = HYPERLIQUID_INFO, *, producer: str,
    environ: dict | None = None,
) -> dict:
    """Refresh the shared control row from the durable ledger.

    Throttle, recovery flag and P0 denials are already durable (written at
    admission time by any process); this records the declared budget and
    current usage and marks the evidence fresh.
    """
    if provider != HYPERLIQUID_INFO:
        raise ValueError("Only the Hyperliquid budget is durable")
    budget = declared_hyperliquid_budget(environ)
    used = _used_by_priority(connection, provider, WINDOW_SECONDS)
    connection.execute(text("""
        INSERT INTO provider_rate_limit_status
            (provider, limit_known, budget_per_window, budget_unit,
             window_seconds, used_in_window, recovery_active,
             used_by_priority, producer, updated_at)
        VALUES (:provider, :known, :budget, 'WEIGHT', :window, :used, false,
                CAST(:used_by AS jsonb), :producer, clock_timestamp())
        ON CONFLICT (provider) DO UPDATE SET
            limit_known = EXCLUDED.limit_known,
            budget_per_window = EXCLUDED.budget_per_window,
            budget_unit = EXCLUDED.budget_unit,
            window_seconds = EXCLUDED.window_seconds,
            used_in_window = EXCLUDED.used_in_window,
            used_by_priority = EXCLUDED.used_by_priority,
            producer = EXCLUDED.producer,
            updated_at = EXCLUDED.updated_at
    """), {"provider": provider, "known": budget is not None, "budget": budget,
           "window": WINDOW_SECONDS, "used": sum(used.values()),
           "used_by": json.dumps(used), "producer": producer})
    return {"provider": provider, "limit_known": budget is not None,
            "budget_per_window": budget, "budget_unit": "WEIGHT",
            "window_seconds": WINDOW_SECONDS, "used_in_window": sum(used.values()),
            "used_by_priority": used}


def rate_limit_evidence(
    connection, provider: str = HYPERLIQUID_INFO, *, now: datetime | None = None
) -> dict:
    """OK only with a declared budget, a fresh status row, no active provider
    throttle and no recent P0 denial. Everything else blocks."""
    try:
        with connection.begin_nested():
            row = connection.execute(text("""
                SELECT limit_known, budget_per_window, budget_unit,
                       window_seconds, recovery_active, throttled_until,
                       last_p0_denied_at, denied_by_priority, updated_at,
                       clock_timestamp() AS db_now
                FROM provider_rate_limit_status WHERE provider = :provider
            """), {"provider": provider}).mappings().first()
            used = _used_by_priority(connection, provider, WINDOW_SECONDS)
    except Exception as exc:
        LOG.warning("Rate limit evidence unavailable: %s", type(exc).__name__)
        return {"provider": provider, "status": "UNVERIFIED",
                "reason": "rate_limit_read_failed"}
    if row is None:
        return {"provider": provider, "status": "UNVERIFIED",
                "reason": "no_rate_limit_evidence"}

    def aware(value):
        if value is None:
            return None
        return value if value.tzinfo else value.replace(tzinfo=UTC)

    now = now or aware(row["db_now"])
    updated = aware(row["updated_at"])
    age = (now - updated).total_seconds()
    detail = {
        "provider": provider,
        "limit_known": row["limit_known"],
        "budget_per_window": row["budget_per_window"],
        "budget_unit": row["budget_unit"],
        "window_seconds": row["window_seconds"],
        "used_in_window": sum(used.values()),
        "used_by_priority": used,
        "denied_by_priority": row["denied_by_priority"],
        "recovery_active": row["recovery_active"],
        "updated_age_seconds": age,
    }
    throttled = aware(row["throttled_until"])
    p0_denied = aware(row["last_p0_denied_at"])
    if not row["limit_known"]:
        return {**detail, "status": "LIMIT_UNKNOWN",
                "reason": "provider_limit_not_declared_fail_closed"}
    if age < -60 or age > STATUS_STALE_SECONDS:
        return {**detail, "status": "STALE", "reason": "limiter_snapshot_stale"}
    if throttled is not None and throttled > now:
        return {**detail, "status": "THROTTLED", "reason": "provider_throttled"}
    p0_age = (now - p0_denied).total_seconds() if p0_denied else None
    if p0_age is not None and p0_age < row["window_seconds"]:
        return {**detail, "status": "P0_STARVED", "reason": "p0_denied_recently"}
    return {**detail, "status": "OK", "reason": None}
