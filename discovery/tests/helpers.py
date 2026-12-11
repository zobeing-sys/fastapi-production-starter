"""Shared fakes for the MVP tests. Everything here is SYNTHETIC; nothing touches a network."""

from __future__ import annotations

from dataclasses import dataclass

from discovery.budget import HyperliquidDiscoveryBudget
from discovery.clients.hyperliquid import HyperliquidDiscoveryReader
from discovery.store import DiscoveryStore

HELIUS_ENV = {"HELIUS_PLAN_MONTHLY_CREDITS": "1000000",
              "HELIUS_RPC_URL": "https://example.invalid/?api-key=SECRET"}


class Clock:
    def __init__(self, t: float = 1_796_000_000.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t

    def advance(self, s: float) -> None:
        self.t += s


@dataclass
class Admission:
    allowed: bool
    reason: str = "ok"
    reservation_id: int | None = 1


class FakeSharedLimiter:
    """Records calls exactly like the Day-1 DurableRateLimiter interface."""

    def __init__(self, allow: bool = True, raise_on_acquire: bool = False) -> None:
        self.allow = allow
        self.raise_on_acquire = raise_on_acquire
        self.acquired: list[tuple[str, int, str]] = []
        self.settled: list[tuple[int, int, int | None]] = []
        self.throttles: list[float | None] = []

    def try_acquire(self, work_class, weight, request_type="unknown"):
        if self.raise_on_acquire:
            raise RuntimeError("ledger unavailable")
        self.acquired.append((work_class, weight, request_type))
        if not self.allow:
            return Admission(False, "p3_ceiling", None)
        return Admission(True, "ok", len(self.acquired))

    def settle(self, reservation_id, weight, items):
        self.settled.append((reservation_id, weight, items))

    def note_throttle(self, retry_after_seconds):
        self.throttles.append(retry_after_seconds)


def store_at(tmp_path, name: str = "d.sqlite") -> DiscoveryStore:
    return DiscoveryStore(str(tmp_path / name))


def hl_reader(store, transport, limiter=None, clock=None, environ=None):
    limiter = limiter or FakeSharedLimiter()
    budget = HyperliquidDiscoveryBudget(store, environ=environ or {}, clock=clock or Clock())
    return HyperliquidDiscoveryReader(budget, transport=transport,
                                      shared_limiter=lambda: limiter), limiter
