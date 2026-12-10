"""
FomoCopy V1 - shared provider rate-limit priority policy.

Priorities (lower number wins):

    P0  current-state confirmation, reconciliation, recovery
    P1  source monitoring, watchlist subscriptions (and clock checks)
    P2  market data, Asset Risk refresh
    P3  Nansen discovery, charts and analytics (and anything unclassified)

Policy:

- Provider limits are never invented. A provider's budget must be declared
  by the operator (from the provider's own documentation) through
  <PROVIDER>_MAX_REQUESTS_PER_MINUTE, e.g. HYPERLIQUID_INFO_MAX_REQUESTS_PER_MINUTE
  or NANSEN_MAX_REQUESTS_PER_MINUTE. With no valid declared limit every
  request is DENIED (fail closed) and execution readiness reports
  BLOCKED_RATE_LIMIT.
- Capacity is protected for P0 with priority ceilings: within one window a
  priority may only consume up to its share of the declared budget
  (P0 100 %, P1 75 %, P2 50 %, P3 25 %). Lower priorities can therefore
  never use the last quarter of the budget, which stays available to P0.
- Anti-starvation: while recovery is active (a signal subject is in a
  loss / recovery state) or P0 was denied within the current window, P2
  and P3 are paused entirely.
- A provider throttle response (HTTP 429) pauses every priority until the
  provider's Retry-After (or one full window when it gives none).
- Nansen credit budgets (app.services.trader_discovery) are unchanged; this
  limiter only adds request admission on top of them.

The limiter is in-process. Hyperliquid requests are made by the single
authoritative position worker (advisory lock), so one process owns that
budget. Its snapshot is persisted to provider_rate_limit_status for health.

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
    NANSEN_DISCOVERY: P3,
    CHARTS_ANALYTICS: P3,
    UNCLASSIFIED: P3,
}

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

    def __init__(self, provider: str, work_class: str, reason: str):
        super().__init__(f"{provider} request denied for {work_class}: {reason}")
        self.provider = provider
        self.work_class = work_class
        self.reason = reason


@dataclass(frozen=True)
class Admission:
    allowed: bool
    provider: str
    work_class: str
    priority: str
    reason: str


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
            ceiling = max(1, math.floor(self.limit * PRIORITY_CEILINGS[priority]))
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
    """Admit one provider request or raise RateLimitDenied (fail closed)."""
    work_class = work_class or current_work_class()
    admission = get_limiter(provider, environ).try_acquire(work_class, cost)
    if not admission.allowed:
        LOG.warning("Rate limit denied provider=%s class=%s priority=%s reason=%s",
                    provider, work_class, admission.priority, admission.reason)
        raise RateLimitDenied(provider, work_class, admission.reason)
    return admission


# ---------------------------------------------------------------------------
# Persistence and evidence
# ---------------------------------------------------------------------------


def persist_rate_limit_status(
    connection, provider: str, *, producer: str, now: datetime | None = None
) -> dict:
    snap = get_limiter(provider).snapshot()
    stamp = now or datetime.now(UTC)
    p0_age = snap["last_p0_denied_seconds_ago"]
    throttled = snap["throttled_for_seconds"]
    connection.execute(text("""
        INSERT INTO provider_rate_limit_status
            (provider, limit_known, max_requests_per_window, window_seconds,
             used_in_window, recovery_active, throttled_until,
             last_p0_denied_at, used_by_priority, denied_by_priority,
             producer, updated_at)
        VALUES (:provider, :known, :limit, :window, :used, :recovery,
                :throttled, :p0, CAST(:used_by AS jsonb),
                CAST(:denied AS jsonb), :producer, :stamp)
        ON CONFLICT (provider) DO UPDATE SET
            limit_known = EXCLUDED.limit_known,
            max_requests_per_window = EXCLUDED.max_requests_per_window,
            window_seconds = EXCLUDED.window_seconds,
            used_in_window = EXCLUDED.used_in_window,
            recovery_active = EXCLUDED.recovery_active,
            throttled_until = EXCLUDED.throttled_until,
            last_p0_denied_at = COALESCE(EXCLUDED.last_p0_denied_at,
                                         provider_rate_limit_status.last_p0_denied_at),
            used_by_priority = EXCLUDED.used_by_priority,
            denied_by_priority = EXCLUDED.denied_by_priority,
            producer = EXCLUDED.producer,
            updated_at = EXCLUDED.updated_at
    """), {
        "provider": provider,
        "known": snap["limit_known"],
        "limit": snap["max_requests_per_window"],
        "window": snap["window_seconds"],
        "used": snap["used_in_window"],
        "recovery": snap["recovery_active"],
        "throttled": stamp + timedelta(seconds=throttled) if throttled else None,
        "p0": stamp - timedelta(seconds=p0_age) if p0_age is not None else None,
        "used_by": json.dumps(snap["used_by_priority"]),
        "denied": json.dumps(snap["denied_by_priority"]),
        "producer": producer,
        "stamp": stamp,
    })
    return snap


def rate_limit_evidence(
    connection, provider: str = HYPERLIQUID_INFO, *, now: datetime | None = None
) -> dict:
    """OK only with a declared limit, a fresh producer snapshot, no active
    provider throttle and no recent P0 denial. Everything else blocks."""
    now = now or datetime.now(UTC)
    try:
        with connection.begin_nested():
            row = connection.execute(text("""
                SELECT limit_known, max_requests_per_window, window_seconds,
                       used_in_window, recovery_active, throttled_until,
                       last_p0_denied_at, used_by_priority, denied_by_priority,
                       updated_at
                FROM provider_rate_limit_status WHERE provider = :provider
            """), {"provider": provider}).mappings().first()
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

    updated = aware(row["updated_at"])
    age = (now - updated).total_seconds()
    detail = {
        "provider": provider,
        "limit_known": row["limit_known"],
        "max_requests_per_window": row["max_requests_per_window"],
        "window_seconds": row["window_seconds"],
        "used_in_window": row["used_in_window"],
        "used_by_priority": row["used_by_priority"],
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
