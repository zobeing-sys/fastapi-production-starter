"""Forward paper copy of the Hyperliquid leaders. No order exists."""

from __future__ import annotations

from datetime import timedelta

from app.paper_strategy import leader_copy as lc
from app.paper_strategy.trend import COST
from app.workers import trader_discovery_worker as worker

START_MS = int(lc.START.timestamp() * 1000)
MIN = 60_000


def fill(t, side, sz, start, px=100.0, coin="BTC"):
    return {"coin": coin, "time": t, "side": side, "sz": str(sz),
            "startPosition": str(start), "px": str(px)}


def candles(prices, coin_start=START_MS):
    return [{"t": coin_start + i * lc.CANDLE_MS, "c": str(p)}
            for i, p in enumerate(prices)]


def test_trader_return_uses_narrowest_window_covering_start():
    hist = [[START_MS - 1000, "10"], [START_MS + 1000, "60"]]
    vals = [[START_MS - 1000, "1000"], [START_MS + 1000, "1050"]]
    p = {"day": {"pnlHistory": [[START_MS + 5, "0"]],
                 "accountValueHistory": [[START_MS + 5, "1"]]},
         "week": {"pnlHistory": hist, "accountValueHistory": vals}}
    assert lc.trader_return(p, START_MS) == (50.0, 1000.0)
    assert lc.trader_return({}, START_MS) is None


def test_copy_pays_delay_and_fees_on_a_round_trip():
    c = {"BTC": candles([100, 101, 110, 111])}
    fills = [fill(START_MS + 10_000, "B", 1, 0),                 # open 1 BTC
             fill(START_MS + 2 * lc.CANDLE_MS, "A", 1, 1)]       # close it
    r = lc.copy_pnl(fills, [], c, {})
    # entry 2 min later -> candle 0 close 100; exit 2 min later -> 110
    assert r["trades"] == 2 and r["open"] == 0
    assert abs(r["pnl"] - (10 - (100 + 110) * COST)) < 1e-9


def test_positions_older_than_start_are_not_copied():
    fills = [fill(START_MS + MIN, "A", 2, 5)]          # trims an old long
    assert lc.copy_pnl(fills, [], {}, {})["trades"] == 0
    # a flip from long 1 to short 2: copier only takes the new short side
    flip = [fill(START_MS + MIN, "A", 3, 1, px=50)]
    r = lc.copy_pnl(flip, [], {}, {"BTC": 40.0})
    assert r["trades"] == 1 and r["open"] == 1
    assert abs(r["pnl"] - (2 * 10 - 2 * 50 * COST)) < 1e-9


def test_funding_is_scaled_to_the_copied_part_and_spot_is_ignored():
    fills = [fill(START_MS + MIN, "B", 1, 0, px=100),
             fill(START_MS + MIN, "B", 5, 0, coin="@107")]
    funding = [{"time": START_MS + 3 * MIN, "delta": {
        "type": "funding", "coin": "BTC", "usdc": "-4", "szi": "2"}}]
    r = lc.copy_pnl(fills, funding, {}, {"BTC": 100.0})
    assert r["trades"] == 1
    assert abs(r["pnl"] - (-2 - 100 * COST)) < 1e-9


def test_evaluate_and_worker_line(monkeypatch):
    lines = []
    monkeypatch.setattr(worker.LOG, "info", lambda m, *a: lines.append(m % a))
    now = lc.START + timedelta(days=2)

    def info(body):
        kind = body["type"]
        if kind == "allMids":
            return {"BTC": "110"}
        if kind == "portfolio":
            return [["week", {
                "pnlHistory": [[START_MS - 1, "0"], [START_MS + 9, "20"]],
                "accountValueHistory": [[START_MS - 1, "1000"]]}]]
        if kind == "userFillsByTime":
            return [fill(START_MS + MIN, "B", 1, 0)]
        if kind == "candleSnapshot":
            return candles([100, 105])
        return []

    r = lc.evaluate(info, now, pause=lambda s: None)
    assert r["leaders"] == len(lc.LEADERS) and r["days"] == 2
    assert r["trader"] == 0.02
    assert r["copy"] == round((10 - 100 * COST) / 1000, 4)
    assert r["copy_positive"] == len(lc.LEADERS)
    assert worker.log_leader_copy_paper(now, info, pause=lambda s: None)
    assert lines[0].startswith("Leader copy paper start=2026-12-29 days=2")


def test_large_group_is_logged_only_from_its_own_start(monkeypatch):
    lines = []
    monkeypatch.setattr(worker.LOG, "info", lambda m, *a: lines.append(m % a))

    def info(body):
        return {} if body["type"] == "allMids" else []

    # portfolio is empty, so no result, but each group logs its own line
    def run(now):
        lines.clear()
        assert worker.log_leader_copy_paper(now, info, pause=lambda s: None)

    run(lc.LARGE_START - timedelta(seconds=1))
    assert len(lines) == 1
    run(lc.LARGE_START + timedelta(days=1))
    assert len(lines) == 2
    assert lines[1].startswith(
        "Leader copy paper large start=2027-01-01 days=1 leaders=0")


def test_groups_hold_distinct_valid_addresses():
    users = lc.LEADERS + lc.LARGE_LEADERS
    assert len(lc.LARGE_LEADERS) == 11
    assert all(len(u) == 42 and u == u.lower() and int(u, 16) for u in users)
    assert len({u[:6] for u in users}) == len(users)   # keys of the log line


def test_worker_never_raises(monkeypatch):
    warned = []
    monkeypatch.setattr(worker.LOG, "warning",
                        lambda m, *a: warned.append(m % a))

    def broken(body):
        raise RuntimeError("down")
    assert worker.log_leader_copy_paper(None, broken,
                                        pause=lambda s: None) is None
    assert warned == ["Leader copy paper unavailable: RuntimeError"]


def test_every_request_type_has_a_known_weight():
    from app.services.rate_limit_priority import hyperliquid_request_weight
    for kind in ("allMids", "portfolio", "userFillsByTime", "userFunding",
                 "candleSnapshot"):
        assert hyperliquid_request_weight({"type": kind}).reserve_weight > 0
