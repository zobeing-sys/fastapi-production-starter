"""Discovery provider budgets. Every check fails closed.

Hyperliquid
-----------
Two layers, both must admit a request:

1. The **shared Day-1 limiter**, unmodified: ``DurableRateLimiter.try_acquire`` on the
   PostgreSQL ledger every FomoCopy process uses. Discovery passes its own work class
   ``MULTICHAIN_DISCOVERY``; the limiter maps unknown classes to P3, so Discovery gets the
   lowest priority, the P3 ceiling (25 % of the declared budget per window) and is paused
   during recovery or after a P0 denial. A missing store or budget denies (Day-1 behaviour).
2. The **Discovery cap**: at most 60 weight per minute (owner decision). One
   ``userFillsByTime`` page reserves its documented worst case (20 + 2000/20 = 120 weight
   with the Day-1 reading of the undocumented per-batch weight), which is more than 60, so
   the cap is enforced as a rolling **120 s window of at most 120 weight**: the average over
   any two minutes stays <= 60 weight/min, and a single page is still possible. Plus a daily
   cap of 30,000 weight. Environment variables may only LOWER these maximums.

Helius (Solana)
---------------
The plan's monthly credits must be declared (``HELIUS_PLAN_MONTHLY_CREDITS``) and must equal
the documented Free-tier value (1,000,000, helius.dev/docs/billing/plans, 2026-12-11).
Anything else means the limit cannot be verified -> every request is denied. Discovery may
use at most 60 % of it per calendar month (UTC), 20,000 credits per day and 4 requests per
second. Credit costs per method are taken from helius.dev/docs/billing/credits; a method
without a documented cost is denied.
"""

from __future__ import annotations

import math
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from discovery.store import DiscoveryStore

DISCOVERY_WORK_CLASS = "MULTICHAIN_DISCOVERY"

HL_MAX_WEIGHT_PER_MINUTE = 60
HL_ROLLING_WINDOW_S = 120
HL_MAX_WEIGHT_PER_DAY = 30_000

HELIUS_DOCUMENTED_FREE_MONTHLY_CREDITS = 1_000_000
HELIUS_MAX_SHARE = 0.60
HELIUS_MAX_CREDITS_PER_DAY = 20_000
HELIUS_MAX_REQUESTS_PER_SECOND = 4
# Documented costs (helius.dev/docs/billing/credits, fetched 2026-12-11): standard RPC 1 credit.
HELIUS_METHOD_CREDITS = {
    "getSignaturesForAddress": 1,
    "getTransaction": 1,
    "getAccountInfo": 1,
    "getMultipleAccounts": 1,
    "getTokenLargestAccounts": 1,
}


class BudgetDenied(RuntimeError):
    def __init__(self, provider: str, reason: str) -> None:
        super().__init__(f"{provider}: {reason}")
        self.provider = provider
        self.reason = reason


def _lowered(env: dict, name: str, maximum: int) -> int:
    """Env may lower a maximum, never raise it. Invalid values fail closed to 0."""
    raw = env.get(name)
    if raw is None or not str(raw).strip():
        return maximum
    try:
        value = int(str(raw).strip())
    except ValueError:
        return 0
    return value if 0 < value <= maximum else 0


@dataclass
class _Window:
    used_window: int
    used_day: int
    used_month: int
    requests_last_second: int


class _UsageLedger:
    def __init__(self, store: DiscoveryStore, provider: str, clock: Callable[[], float]) -> None:
        self.store, self.provider, self.clock = store, provider, clock

    def usage(self, window_s: float) -> _Window:
        now = self.clock()
        dt = datetime.fromtimestamp(now, UTC)
        q = self.store.db.execute
        p = self.provider
        return _Window(
            used_window=q("SELECT COALESCE(SUM(units),0) FROM provider_usage WHERE provider=? "
                          "AND at_epoch > ?", (p, now - window_s)).fetchone()[0],
            used_day=q("SELECT COALESCE(SUM(units),0) FROM provider_usage WHERE provider=? "
                       "AND day = ?", (p, dt.strftime("%Y-%m-%d"))).fetchone()[0],
            used_month=q("SELECT COALESCE(SUM(units),0) FROM provider_usage WHERE provider=? "
                         "AND month = ?", (p, dt.strftime("%Y-%m"))).fetchone()[0],
            requests_last_second=q("SELECT COUNT(*) FROM provider_usage WHERE provider=? "
                                   "AND at_epoch > ?", (p, now - 1.0)).fetchone()[0],
        )

    def record(self, method: str, units: int, outcome: str) -> int:
        now = self.clock()
        dt = datetime.fromtimestamp(now, UTC)
        with self.store.tx() as db:
            cur = db.execute(
                "INSERT INTO provider_usage"
                " (provider, method, units, outcome, at_epoch, day, month) VALUES (?,?,?,?,?,?,?)",
                (self.provider, method, units, outcome, now, dt.strftime("%Y-%m-%d"),
                 dt.strftime("%Y-%m")),
            )
            return cur.lastrowid

    def settle(self, usage_id: int, units: int, outcome: str) -> None:
        with self.store.tx() as db:
            db.execute("UPDATE provider_usage SET units = ?, outcome = ? WHERE id = ?",
                       (units, outcome, usage_id))


class HyperliquidDiscoveryBudget:
    provider = "hyperliquid_info"

    def __init__(self, store: DiscoveryStore, *, environ: dict | None = None,
                 clock: Callable[[], float] = time.time) -> None:
        env = os.environ if environ is None else environ
        self.per_minute = _lowered(env, "DISCOVERY_HL_MAX_WEIGHT_PER_MINUTE",
                                   HL_MAX_WEIGHT_PER_MINUTE)
        self.per_day = _lowered(env, "DISCOVERY_HL_MAX_WEIGHT_PER_DAY", HL_MAX_WEIGHT_PER_DAY)
        self.ledger = _UsageLedger(store, self.provider, clock)

    @property
    def window_limit(self) -> int:
        return self.per_minute * HL_ROLLING_WINDOW_S // 60

    def reserve(self, request_type: str, weight: int) -> int:
        if self.per_minute <= 0 or self.per_day <= 0:
            raise BudgetDenied(self.provider, "discovery_budget_invalid_fail_closed")
        if weight <= 0 or weight > self.window_limit:
            raise BudgetDenied(self.provider, "request_exceeds_discovery_window")
        u = self.ledger.usage(HL_ROLLING_WINDOW_S)
        if u.used_window + weight > self.window_limit:
            raise BudgetDenied(self.provider, "discovery_minute_budget_reached")
        if u.used_day + weight > self.per_day:
            raise BudgetDenied(self.provider, "discovery_daily_budget_reached")
        return self.ledger.record(request_type, weight, "RESERVED")

    def settle(self, usage_id: int, weight: int, outcome: str) -> None:
        self.ledger.settle(usage_id, weight, outcome)


class HeliusCreditBudget:
    provider = "helius"

    def __init__(self, store: DiscoveryStore, *, environ: dict | None = None,
                 clock: Callable[[], float] = time.time) -> None:
        env = os.environ if environ is None else environ
        raw = env.get("HELIUS_PLAN_MONTHLY_CREDITS")
        try:
            plan = int(str(raw).strip()) if raw is not None else None
        except ValueError:
            plan = None
        # Only the documented Free-tier value is verified (no paid plan, MC-7).
        self.plan_verified = plan == HELIUS_DOCUMENTED_FREE_MONTHLY_CREDITS
        self.monthly_cap = (
            math.floor(HELIUS_DOCUMENTED_FREE_MONTHLY_CREDITS * HELIUS_MAX_SHARE)
            if self.plan_verified else 0
        )
        if self.monthly_cap:
            self.monthly_cap = _lowered(
                env, "DISCOVERY_HELIUS_MAX_CREDITS_PER_MONTH", self.monthly_cap
            )
        self.per_day = _lowered(env, "DISCOVERY_HELIUS_MAX_CREDITS_PER_DAY",
                                HELIUS_MAX_CREDITS_PER_DAY)
        self.rps = _lowered(env, "DISCOVERY_HELIUS_MAX_RPS", HELIUS_MAX_REQUESTS_PER_SECOND)
        self.ledger = _UsageLedger(store, self.provider, clock)

    def reserve(self, method: str) -> int:
        if not self.plan_verified or self.monthly_cap <= 0:
            raise BudgetDenied(self.provider, "plan_limits_unverified_fail_closed")
        if method not in HELIUS_METHOD_CREDITS:
            raise BudgetDenied(self.provider, f"undocumented_method_cost:{method}")
        if self.per_day <= 0 or self.rps <= 0:
            raise BudgetDenied(self.provider, "discovery_budget_invalid_fail_closed")
        credits = HELIUS_METHOD_CREDITS[method]
        u = self.ledger.usage(1.0)
        if u.requests_last_second >= self.rps:
            raise BudgetDenied(self.provider, "rps_limit_reached")
        if u.used_day + credits > self.per_day:
            raise BudgetDenied(self.provider, "daily_credit_budget_reached")
        if u.used_month + credits > self.monthly_cap:
            raise BudgetDenied(self.provider, "monthly_credit_budget_reached")
        return self.ledger.record(method, credits, "RESERVED")

    def settle(self, usage_id: int, outcome: str) -> None:
        row = self.ledger.store.db.execute(
            "SELECT units FROM provider_usage WHERE id = ?", (usage_id,)
        ).fetchone()
        # Credits are charged even on provider errors (conservative): keep the units.
        self.ledger.settle(usage_id, row[0] if row else 0, outcome)

    def snapshot(self) -> dict:
        u = self.ledger.usage(1.0)
        return {
            "plan_verified": self.plan_verified,
            "monthly_cap": self.monthly_cap,
            "used_month": u.used_month,
            "daily_cap": self.per_day,
            "used_day": u.used_day,
            "max_rps": self.rps,
        }
