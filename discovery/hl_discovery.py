"""Hyperliquid wallet discovery (read-only).

Candidate finding uses the public coin-level ``trades`` WebSocket stream, whose messages
include ``users: [buyer, seller]`` (Hyperliquid docs, WsTrade). Leaders' trades and candidate
trades on the subscribed coins are therefore visible with **zero REST weight** and **without
any user-specific subscription** (the 10-unique-user WS limit per IP stays with the Watchlist).

REST (``userFillsByTime``) is used only to verify promoted candidates, through the Discovery
budget and the shared Day-1 limiter (``HyperliquidDiscoveryReader``).
"""

from __future__ import annotations

import asyncio
import json
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from discovery.attribution import attribute_event
from discovery.clients.hyperliquid import HyperliquidDiscoveryReader
from discovery.core.evidence import Evidence, EvidenceSource
from discovery.core.hyperliquid_normalizer import FillNormalizationError, normalize_fill
from discovery.core.identity import Chain, WalletRef
from discovery.store import DiscoveryStore

WS_URL = "wss://api.hyperliquid.xyz/ws"
HL_MAX_LAG = timedelta(seconds=300)  # FD-15
MAX_STREAM_COINS = 5
ALLOWED_WS_SUBSCRIPTIONS = frozenset({"trades"})  # coin-level only; never user-specific


# Leader trades on the same coin and side less than this apart belong to ONE decision
# (a taker order that sweeps the book prints many trades in the same block / millisecond).
DECISION_MERGE_MS = 1_000


@dataclass
class LeaderDecision:
    """One leader decision: consecutive same-coin, same-side trades (any number of fills)."""

    leader_key: str
    coin: str
    side: str  # 'B' bought, 'A' sold
    first_ms: int
    last_ms: int
    first_tid: int
    fills: int = 1

    @property
    def ref(self) -> str:
        return f"hl:{self.coin}:decision:{self.first_tid}"


class TradeStreamProcessor:
    """Turns public trades into (leader -> candidate) observations. Pure, no I/O.

    Observations are counted per DISTINCT LEADER DECISION, never per fill: a candidate trade
    is attributed to at most one decision (the latest same-coin, same-side leader decision
    that started strictly before it, within the lag), and repeated candidate trades after the
    same decision count once (unique per leader_ref). Promotion therefore needs trades after
    >= 3 different leader decisions.
    """

    def __init__(self, store: DiscoveryStore, leaders: Iterable[WalletRef],
                 max_lag: timedelta = HL_MAX_LAG,
                 merge_ms: int = DECISION_MERGE_MS) -> None:
        self.store = store
        self.leaders = {w.address: w for w in leaders if w.chain is Chain.HYPERCORE_MAINNET}
        self.max_lag_ms = int(max_lag.total_seconds() * 1000)
        self.merge_ms = merge_ms
        self.recent: dict[str, deque[LeaderDecision]] = {}
        self.decisions: dict[str, int] = {}  # leader_key -> distinct decisions seen

    def _leader_trade(self, buf: deque, leader: WalletRef, coin: str, side: str, t: int,
                      tid: int) -> None:
        for d in reversed(buf):
            if d.leader_key == leader.key and d.side == side:
                if t - d.last_ms <= self.merge_ms:
                    d.last_ms = max(d.last_ms, t)
                    d.fills += 1
                    return
                break
        buf.append(LeaderDecision(leader.key, coin, side, t, t, tid))
        self.decisions[leader.key] = self.decisions.get(leader.key, 0) + 1

    def on_trade(self, trade: dict) -> int:
        coin = trade["coin"]
        t = int(trade["time"])
        tid = int(trade["tid"])
        users = [u.lower() for u in trade.get("users", [])]
        if len(users) != 2:
            return 0
        buf = self.recent.setdefault(coin, deque())
        while buf and t - buf[0].last_ms > self.max_lag_ms:
            buf.popleft()
        obs = 0
        for side, user in (("B", users[0]), ("A", users[1])):
            leader = self.leaders.get(user)
            if leader is not None:
                self._leader_trade(buf, leader, coin, side, t, tid)
                continue
            cand = WalletRef.of(Chain.HYPERCORE_MAINNET, user)
            seen: set[str] = set()
            for d in reversed(buf):  # latest decision first, one per leader
                if d.side != side or d.leader_key in seen:
                    continue
                lag = t - d.first_ms
                if t <= d.last_ms:  # during the decision itself: ambiguous, never counts
                    seen.add(d.leader_key)
                    continue
                if lag > self.max_lag_ms:
                    continue
                seen.add(d.leader_key)
                if self.store.record_observation(
                    Chain.HYPERCORE_MAINNET.value, d.leader_key, cand.key, d.ref,
                    f"hl:{coin}:tid:{tid}", lag / 1000,
                ):
                    obs += 1
        return obs


def subscription_messages(coins: list[str]) -> list[dict]:
    if not coins or len(coins) > MAX_STREAM_COINS:
        raise ValueError(f"stream 1..{MAX_STREAM_COINS} coins")
    msgs = [{"method": "subscribe", "subscription": {"type": "trades", "coin": c}} for c in coins]
    for m in msgs:
        assert m["subscription"]["type"] in ALLOWED_WS_SUBSCRIPTIONS
        assert "user" not in m["subscription"]
    return msgs


async def run_trades_stream(
    processor: TradeStreamProcessor,
    coins: list[str],
    *,
    duration_s: float,
    connect: Callable | None = None,
) -> int:
    """One WebSocket connection, coin-level trades only, for ``duration_s`` seconds."""
    if connect is None:
        from websockets.asyncio.client import connect as ws_connect

        connect = ws_connect
    total = 0
    loop = asyncio.get_running_loop()
    deadline = loop.time() + duration_s
    async with connect(WS_URL) as ws:
        for m in subscription_messages(coins):
            await ws.send(json.dumps(m))
        while loop.time() < deadline:
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=max(0.1, deadline - loop.time()))
            except TimeoutError:
                break
            msg = json.loads(raw)
            if msg.get("channel") == "trades":
                for tr in msg.get("data", []):
                    total += processor.on_trade(tr)
    return total


def ingest_fills(
    reader: HyperliquidDiscoveryReader,
    store: DiscoveryStore,
    wallet: WalletRef,
    *,
    since: datetime,
    until: datetime,
    max_pages: int = 5,
    fixture: bool = False,
) -> dict:
    """Verify a promoted candidate (or a leader): fetch its fills in the window and store them
    with coverage. Fails closed through the reader's budgets."""
    if wallet.chain is not Chain.HYPERCORE_MAINNET:
        raise ValueError("Hyperliquid discovery only accepts HyperCore wallets")
    start_ms, end_ms = int(since.timestamp() * 1000), int(until.timestamp() * 1000)
    fills, complete = reader.fills_window(wallet.address, start_ms, end_ms, max_pages=max_pages)
    now = datetime.now(UTC)
    events, skipped = [], 0
    for f in fills:
        ev = Evidence(
            source=EvidenceSource.FIXTURE if fixture else EvidenceSource.HYPERLIQUID_INFO_API,
            stands_in_for=EvidenceSource.HYPERLIQUID_INFO_API if fixture else None,
            method="info:userFillsByTime",
            retrieved_at=now,
            payload=f,
        )
        try:
            events.append(normalize_fill(wallet.address, f, ev))
        except FillNormalizationError:
            skipped += 1  # spot / malformed: not part of the perp MVP
    attrs = {e.event_id: attribute_event(store, e) for e in events}
    inserted, dup = store.ingest(
        f"hl:userFillsByTime|{wallet.key}", events, {"last_time_ms": end_ms},
        coverage_from=since if complete else None, coverage_complete=complete,
        attributions=attrs,
    )
    return {"wallet": wallet.key, "fills": len(fills), "inserted": inserted,
            "duplicates": dup, "skipped_non_perp": skipped, "coverage_complete": complete}
