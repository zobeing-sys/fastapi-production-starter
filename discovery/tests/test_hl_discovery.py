import asyncio
import json

import pytest

from discovery.core.identity import Chain, WalletRef
from discovery.hl_discovery import (
    TradeStreamProcessor,
    ingest_fills,
    run_trades_stream,
    subscription_messages,
)

from .core.factory import T0, evm_addr, hl_fill
from .helpers import Clock, hl_reader, store_at

LEADER = WalletRef.of(Chain.HYPERCORE_MAINNET, evm_addr("hl-leader"))
OTHER = evm_addr("hl-other")
CP = evm_addr("hl-counterparty")


def trade(buyer, seller, t_ms, tid, coin="BTC"):
    return {"coin": coin, "side": "B", "px": "100", "sz": "1", "time": t_ms, "tid": tid,
            "hash": "0x0", "users": [buyer, seller]}


def test_subscriptions_are_coin_level_trades_only():
    msgs = subscription_messages(["BTC", "ETH"])
    assert all(m["subscription"] == {"type": "trades", "coin": c}
               for m, c in zip(msgs, ["BTC", "ETH"], strict=True))
    with pytest.raises(ValueError):
        subscription_messages(["A", "B", "C", "D", "E", "F"])
    with pytest.raises(ValueError):
        subscription_messages([])


def test_stream_processor_records_same_side_followers_within_300s(tmp_path):
    store = store_at(tmp_path)
    p = TradeStreamProcessor(store, [LEADER])
    other = WalletRef.of(Chain.HYPERCORE_MAINNET, OTHER).key
    t = 1_000_000

    def obs_for(key):
        return sum(r["observations"] for r in store.candidate_rows() if r["candidate_key"] == key)

    p.on_trade(trade(LEADER.address, CP, t, 1))          # leader buys
    p.on_trade(trade(OTHER, CP, t, 2))                   # same instant: never counts
    assert obs_for(other) == 0
    p.on_trade(trade(CP, OTHER, t + 5_000, 3))           # OTHER sells: opposite side
    assert obs_for(other) == 0
    p.on_trade(trade(OTHER, CP, t + 10_000, 4))          # OTHER buys 10 s later
    assert obs_for(other) == 1
    p.on_trade(trade(OTHER, CP, t + 10_500, 5))          # same leader trade: still one
    assert obs_for(other) == 1
    p.on_trade(trade(OTHER, CP, t + 301_000, 6))         # leader trade expired (> 300 s)
    assert obs_for(other) == 1
    assert all(r["status"] == "OBSERVED" for r in store.candidate_rows())
    assert LEADER.key not in {r["candidate_key"] for r in store.candidate_rows()}


def test_run_trades_stream_with_fake_socket(tmp_path):
    sent = []

    class FakeWS:
        def __init__(self):
            self.msgs = [json.dumps({"channel": "trades", "data": [
                trade(LEADER.address, CP, 1_000, 1), trade(OTHER, CP, 2_000, 2)]})]

        async def send(self, m):
            sent.append(json.loads(m))

        async def recv(self):
            if self.msgs:
                return self.msgs.pop(0)
            await asyncio.sleep(10)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    p = TradeStreamProcessor(store_at(tmp_path), [LEADER])
    n = asyncio.run(run_trades_stream(p, ["BTC"], duration_s=0.3, connect=lambda url: FakeWS()))
    assert n == 1
    assert sent == [{"method": "subscribe", "subscription": {"type": "trades", "coin": "BTC"}}]


def test_ingest_fills_stores_events_with_coverage_and_builder_fee_unverified(tmp_path):
    store = store_at(tmp_path)
    f = [hl_fill(coin="BTC", side="B", sz=1, px=100, start=0, t=T0, tid=11, dir_="Open Long",
                 builder_fee="0.01"),
         hl_fill(coin="BTC", side="A", sz=1, px=101, start=1, t=T0.replace(hour=13), tid=12,
                 dir_="Close Long"),
         hl_fill(coin="@107", side="B", sz=1, px=1, start=0, t=T0, tid=13)]
    reader, lim = hl_reader(store, transport=lambda b: f, clock=Clock())
    res = ingest_fills(reader, store, LEADER, since=T0.replace(hour=0), until=T0.replace(hour=23),
                       fixture=True)
    assert res["inserted"] == 2 and res["skipped_non_perp"] == 1 and res["coverage_complete"]
    evs = store.events_for(LEADER.key)
    a = store.attribution_for(evs[0].event_id)
    # builderFee present but no builder address and no builder-fills link: app stays unknown
    assert a["execution_app"] is None and not a["execution_app_verified"]
    assert lim.acquired[0][0] == "MULTICHAIN_DISCOVERY"
