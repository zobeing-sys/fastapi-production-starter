"""Forward paper test of the daily trend strategy. No order exists."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from app.paper_strategy import trend
from app.workers import trader_discovery_worker as worker

DAY = trend.DAY_MS
START_MS = int(trend.START.timestamp() * 1000)


def candles(prices, first_ms):
    return [{"t": first_ms + i * DAY, "o": p, "c": p} for i, p in
            enumerate(prices)]


def test_a_rising_coin_is_held_long_after_start_and_pays_costs():
    # 60 days before START at 100 rising 1 a day, then +1 % a day for 5 days
    before = [100 + i for i in range(60)]
    after = [before[-1] * 1.01 ** k for k in range(1, 7)]
    data = candles(before + after, START_MS - 60 * DAY)
    r = trend.coin_result(data, {}, START_MS)
    assert r["position"] == 1 and r["days"] == 5 and r["trades"] == 1
    gross = 1.01 ** 5 - 1
    total = 1.0
    for x in r["returns"]:
        total *= 1 + x
    assert abs((total - 1) - (gross - trend.COST)) < 0.001  # one entry cost


def test_funding_is_paid_by_a_long_position():
    before = [100 + i for i in range(60)]
    data = candles(before + [160, 160, 160], START_MS - 60 * DAY)
    hour = START_MS // trend.HOUR_MS
    r = trend.coin_result(data, {hour + k: 0.0001 for k in range(24)},
                          START_MS)
    assert abs(r["returns"][0] - (-trend.COST - 0.0024)) < 1e-9


def test_not_enough_history_gives_no_result_and_portfolio_still_reads():
    assert trend.coin_result(candles([1, 2, 3], START_MS), {}, START_MS) is None
    p = trend.portfolio({"BTC": None})
    assert p["mode"] == "PAPER" and p["days"] == 0 and p["coins"] == 0


def test_due_once_a_day_after_the_close_and_never_before_start():
    assert not trend.due(trend.START - timedelta(hours=1), None)
    at = trend.START + timedelta(minutes=15)
    assert trend.due(at, None)
    assert not trend.due(at + timedelta(hours=5), date(2026, 12, 25))
    assert trend.due(at + timedelta(days=1), date(2026, 12, 25))


def test_worker_logs_the_paper_line_and_never_raises(monkeypatch):
    lines = []
    monkeypatch.setattr(worker.LOG, "info",
                        lambda msg, *a: lines.append(msg % a))
    before = [100 + i for i in range(60)]
    series = candles(before + [161, 162, 163], START_MS - 60 * DAY)

    def info(body):
        return series if body["type"] == "candleSnapshot" else []

    now = trend.START + timedelta(days=2, minutes=15)
    result = worker.log_trend_paper(now, info=info, pause=lambda s: None)
    assert result["coins"] == len(trend.COINS) and result["days"] == 2
    assert lines[-1].startswith("Trend paper start=2026-12-25 days=2 ")
    assert "BTC:LONG" in lines[-1]

    def broken(body):
        raise TimeoutError

    assert worker.log_trend_paper(now, info=broken, pause=lambda s: None) is None
    monkeypatch.setenv("TREND_PAPER_ENABLED", "false")
    assert worker.log_trend_paper(now, info=info, pause=lambda s: None) is None
    assert datetime.now(UTC) > trend.START - timedelta(days=365)


def test_a_refused_read_waits_and_is_tried_again(monkeypatch):
    from app.services import hyperliquid_account_state as state
    from app.services.rate_limit_priority import RateLimitDenied

    calls, waits = [], []

    def post(body):
        calls.append(body)
        if len(calls) < 3:
            raise RateLimitDenied("hyperliquid_info", "MARKET_DATA",
                                  "priority_ceiling_reached", 4.0)
        return ["ok"]

    monkeypatch.setattr(state, "post_info_request", post)
    assert worker.trend_info({"type": "x"}, wait=waits.append) == ["ok"]
    assert waits == [4.0, 4.0] and len(calls) == 3
    calls.clear()
    try:
        worker.trend_info({"type": "x"}, attempts=2, wait=waits.append)
    except RateLimitDenied:
        pass
    else:
        raise AssertionError("the last refusal must be raised")


def test_the_limiter_knows_the_size_of_the_reads_it_must_admit():
    from app.services.rate_limit_priority import hyperliquid_request_weight

    candles_w = hyperliquid_request_weight(
        {"type": "candleSnapshot", "req": {"coin": "BTC"}}, environ={})
    funding_w = hyperliquid_request_weight(
        {"type": "fundingHistory", "coin": "BTC"}, environ={})
    assert candles_w.max_items == 5000 and funding_w.max_items == 500
    assert candles_w.reserve_weight > candles_w.base_weight


def test_funding_is_read_page_after_page():
    pages = []

    def info(body):
        if body["type"] == "candleSnapshot":
            return []
        pages.append(body["startTime"])
        n = 500 if len(pages) == 1 else 3
        return [{"time": body["startTime"] + i * 3_600_000,
                 "fundingRate": "0"} for i in range(n)]

    trend.evaluate(lambda b: info(b) if b.get("coin") == "BTC" else [],
                   trend.START + timedelta(days=30), pause=lambda s: None)
    assert len(pages) == 2 and pages[1] == START_MS + 499 * 3_600_000 + 1
