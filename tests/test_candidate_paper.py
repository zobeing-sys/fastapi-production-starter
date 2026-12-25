"""Forward paper test of the two candidate strategies. No order exists."""

from __future__ import annotations

from datetime import UTC, datetime

from app.paper_strategy import candidates as cand
from app.paper_strategy import trend
from app.workers import trader_discovery_worker as worker

DAY = trend.DAY_MS
START_MS = int(trend.START.timestamp() * 1000)


def candles(prices, first_ms):
    return [{"t": first_ms + i * DAY, "o": p, "c": p} for i, p in
            enumerate(prices)]


def rising(n, step=0.002):
    p = [100.0]
    for k in range(n - 1):
        p.append(p[-1] * (1 + step + (0.01 if k % 2 else -0.01)))
    return p


def test_weight_is_positive_in_an_uptrend_and_capped():
    p = rising(300)
    w = cand.ensemble_weight(p, 299)
    assert 0 < w <= cand.MAX_WEIGHT
    flat = [100.0 * (1.0001 ** k) for k in range(300)]   # almost no volatility
    assert cand.ensemble_weight(flat, 299) == cand.MAX_WEIGHT


def test_weight_is_negative_in_a_downtrend():
    p = list(reversed(rising(300)))
    assert cand.ensemble_weight(p, 299) < 0


def test_ensemble_needs_250_days_before_start():
    short = candles(rising(100), START_MS - 95 * DAY)
    assert cand.ensemble_result(short, {}, START_MS) is None


def test_ensemble_result_pays_costs_on_entry():
    before = rising(cand.HISTORY_DAYS)
    data = candles(before + [before[-1]] * 4, START_MS - cand.HISTORY_DAYS * DAY)
    r = cand.ensemble_result(data, {}, START_MS)
    assert r["days"] == 3 and r["changes"] >= 1
    w = cand.ensemble_weight([float(x["c"]) for x in data], cand.HISTORY_DAYS - 1)
    assert abs(r["returns"][0] + trend.COST * abs(w)) < 1e-9   # flat price


def test_carry_collects_funding_after_one_entry_cost():
    hour = START_MS // trend.HOUR_MS
    funding = {hour + k: 0.0001 for k in range(48)}
    r = cand.carry_result(funding, START_MS, START_MS + 2 * DAY + 5)
    assert r["days"] == 2
    assert abs(r["returns"][0] - (0.0024 - 2 * trend.COST)) < 1e-12
    assert abs(r["returns"][1] - 0.0024) < 1e-12


def test_evaluate_and_worker_line(monkeypatch):
    lines = []
    monkeypatch.setattr(worker.LOG, "info", lambda m, *a: lines.append(m % a))
    now = datetime.fromtimestamp((START_MS + 3 * DAY + 600_000) / 1000, UTC)
    prices = rising(cand.HISTORY_DAYS + 4)
    data = candles(prices, START_MS - cand.HISTORY_DAYS * DAY)
    hour = START_MS // trend.HOUR_MS

    def info(body):
        if body["type"] == "candleSnapshot":
            return data
        return [{"time": (hour + k) * trend.HOUR_MS, "fundingRate": "0.00001"}
                for k in range(72)]

    result = cand.evaluate(info, now, pause=lambda s: None)
    assert result["mode"] == "PAPER"
    assert set(result["ensemble"]["weights"]) == {"BTC", "ETH"}
    assert result["carry"]["days"] == 3
    assert worker.log_candidate_paper(now, info, pause=lambda s: None)
    assert lines and lines[0].startswith("Candidate paper start=2026-12-25")


def test_worker_never_raises(monkeypatch):
    warned = []
    monkeypatch.setattr(worker.LOG, "warning",
                        lambda m, *a: warned.append(m % a))
    def broken(body):
        raise RuntimeError("down")
    assert worker.log_candidate_paper(datetime.now(UTC), broken,
                                      pause=lambda s: None) is None
    assert warned == ["Candidate paper unavailable: RuntimeError"]
