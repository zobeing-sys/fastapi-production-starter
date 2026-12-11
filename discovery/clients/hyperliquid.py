"""Read-only Hyperliquid client for Discovery.

* Only ``POST /info`` with an allowlisted request type. There is no ``/exchange`` URL, no
  signing, no order type anywhere in this module (asserted by tests).
* Every request passes the Discovery cap AND the unmodified shared Day-1 limiter
  (``app.services.rate_limit_priority``) with work class ``MULTICHAIN_DISCOVERY`` (P3).
  Any denial, unknown weight or unavailable limiter fails closed.
* WebSocket use is limited to coin-level ``trades`` subscriptions (see ``hl_discovery``);
  no user-specific subscription type is allowed, so the 10-unique-user WS limit per IP stays
  with the Watchlist.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Protocol
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from discovery.budget import DISCOVERY_WORK_CLASS, BudgetDenied, HyperliquidDiscoveryBudget

INFO_URL = "https://api.hyperliquid.xyz/info"
ALLOWED_INFO_TYPES = frozenset({"userFillsByTime", "approvedBuilders"})
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
FILLS_PAGE_LIMIT = 2000  # documented max fills per response
FILLS_REACHABLE = 10_000  # documented: only the 10,000 most recent fills are available


class ProviderThrottled(RuntimeError):
    def __init__(self, retry_after: float | None) -> None:
        super().__init__("provider throttled")
        self.retry_after = retry_after


class SharedLimiter(Protocol):
    def try_acquire(self, work_class: str, weight: int, request_type: str = "unknown"): ...
    def settle(self, reservation_id: int, weight: int, items: int | None) -> None: ...
    def note_throttle(self, retry_after_seconds: float | None) -> None: ...


Transport = Callable[[dict], object]


def default_transport(body: dict) -> object:
    req = Request(
        INFO_URL,
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    try:
        with urlopen(req, timeout=15) as resp:  # noqa: S310 - fixed https URL
            if getattr(resp, "status", None) != 200:
                raise RuntimeError("Hyperliquid info request failed")
            raw = resp.read(MAX_RESPONSE_BYTES + 1)
    except HTTPError as exc:
        if exc.code == 429:
            retry = exc.headers.get("Retry-After") if exc.headers else None
            raise ProviderThrottled(float(retry) if retry and retry.isdigit() else None) from exc
        raise
    if len(raw) > MAX_RESPONSE_BYTES:
        raise RuntimeError("Hyperliquid response too large")
    return json.loads(raw)


def default_shared_limiter() -> SharedLimiter:
    # Imported lazily: the Day-1 limiter is used as-is, never modified.
    from app.services.rate_limit_priority import hyperliquid_limiter

    return hyperliquid_limiter()


def _documented_weight(body: dict):
    from app.services.rate_limit_priority import hyperliquid_request_weight

    return hyperliquid_request_weight(body)


class HyperliquidDiscoveryReader:
    def __init__(
        self,
        budget: HyperliquidDiscoveryBudget,
        *,
        transport: Transport = default_transport,
        shared_limiter: Callable[[], SharedLimiter] = default_shared_limiter,
        weight_fn: Callable[[dict], object] = _documented_weight,
    ) -> None:
        self.budget = budget
        self.transport = transport
        self.shared_limiter = shared_limiter
        self.weight_fn = weight_fn

    def info(self, body: dict) -> object:
        rtype = body.get("type")
        if rtype not in ALLOWED_INFO_TYPES:
            raise BudgetDenied("hyperliquid_info", f"request_type_not_allowed:{rtype}")
        try:
            weight = self.weight_fn(body)
        except ValueError as exc:
            raise BudgetDenied("hyperliquid_info", f"unknown_weight_fail_closed:{exc}") from exc
        usage_id = self.budget.reserve(rtype, weight.reserve_weight)
        try:
            limiter = self.shared_limiter()
            adm = limiter.try_acquire(DISCOVERY_WORK_CLASS, weight.reserve_weight, rtype)
        except Exception as exc:  # limiter unavailable -> fail closed
            self.budget.settle(usage_id, 0, "SHARED_LIMITER_UNAVAILABLE")
            raise BudgetDenied("hyperliquid_info", "shared_limiter_unavailable") from exc
        if not getattr(adm, "allowed", False):
            self.budget.settle(usage_id, 0, "SHARED_LIMITER_DENIED")
            raise BudgetDenied("hyperliquid_info", f"shared_limiter:{adm.reason}")
        try:
            payload = self.transport(body)
        except ProviderThrottled as exc:
            limiter.note_throttle(exc.retry_after)
            limiter.settle(adm.reservation_id, weight.settled_weight(None), None)
            self.budget.settle(usage_id, weight.reserve_weight, "THROTTLED")
            raise
        except BaseException:
            limiter.settle(adm.reservation_id, weight.settled_weight(None), None)
            self.budget.settle(usage_id, weight.reserve_weight, "FAILED")
            raise
        items = len(payload) if isinstance(payload, list) else None
        settled = weight.settled_weight(items if weight.items_per_batch else None)
        limiter.settle(adm.reservation_id, settled, items)
        self.budget.settle(usage_id, settled, "OK")
        return payload

    def fills_window(
        self, address: str, start_ms: int, end_ms: int, *, max_pages: int = 5
    ) -> tuple[list[dict], bool]:
        """All fills in [start_ms, end_ms], deduplicated by tid.

        Returns (fills, coverage_complete). Coverage is incomplete when the page budget runs
        out or when the 10,000 reachable fills are exhausted, because older fills inside the
        window may then be missing (documented API limit).
        """
        seen: dict[int, dict] = {}
        start = start_ms
        for _ in range(max_pages):
            page = self.info(
                {"type": "userFillsByTime", "user": address, "startTime": start, "endTime": end_ms}
            )
            if not isinstance(page, list):
                raise ValueError("unexpected userFillsByTime payload")
            for f in page:
                seen[int(f["tid"])] = f
            if len(page) < FILLS_PAGE_LIMIT:
                return sorted(seen.values(), key=lambda f: (f["time"], f["tid"])), \
                    len(seen) < FILLS_REACHABLE
            newest = max(int(f["time"]) for f in page)
            if newest <= start:  # 2,000 fills in one millisecond: cannot page safely
                break
            start = newest  # inclusive overlap; dedup by tid
        return sorted(seen.values(), key=lambda f: (f["time"], f["tid"])), False
