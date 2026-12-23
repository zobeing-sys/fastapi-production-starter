"""The validated trader selection rule, as pure functions.

docs/specs/TRADER_SELECTION_RULE.md, section 2. Every value is measured from
public Hyperliquid data (``portfolio`` and ``userFillsByTime``). A value that
cannot be measured is None and its filter FAILS: nothing is ever invented.

Starting thresholds (owner-validated, adjustable by a new policy version):

- at least 90 days of history;
- PnL positive over both 30 and 90 days;
- maximum drawdown over 90 days at most 35 %;
- no single order above 50 % of the realized gains over 90 days;
- copyable rhythm: at most 100 fills a day on average over 90 days.

The score ranks the traders that pass: 90-day return minus half the 90-day
drawdown, in percentage points. A trader the owner follows gets a ranking
bonus (``OWNER_FOLLOW_BONUS``); it still has to pass every filter.

The leverage a trader uses is not a filter (owner decision, 2026-12-22).

SHADOW ONLY. NO TRADING.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

POLICY_VERSION = "trader-selection-v1.0.0"

DAY_MS = 86_400_000
WINDOW_DAYS = 90
MIN_HISTORY_DAYS = 90
MAX_DRAWDOWN_PCT = Decimal("35")
MAX_TOP_TRADE_SHARE_PCT = Decimal("50")
MAX_FILLS_PER_DAY = Decimal("100")
DRAWDOWN_WEIGHT = Decimal("0.5")
OWNER_FOLLOW_BONUS = Decimal("10")
MEMBER_STICKINESS = Decimal("5")

HUNDRED = Decimal("100")
# Below this account value at the start of the window, a percentage return
# or drawdown means nothing (a few cents turned into millions reads as
# 10^14 %, seen on 2026-12-23): both stay unmeasured and the trader fails.
MIN_BASE_EQUITY_USD = Decimal("100")
# Largest percentage the evaluation table can hold (NUMERIC(20, 6)).
MAX_STORED_PCT = Decimal("1e13")


@dataclass(frozen=True)
class PortfolioMetrics:
    history_days: int | None
    pnl_30d: Decimal | None
    pnl_90d: Decimal | None
    return_90d_pct: Decimal | None
    max_drawdown_pct: Decimal | None


@dataclass(frozen=True)
class FillMetrics:
    fills: int
    truncated: bool
    fills_per_day: Decimal | None
    top_trade_share_pct: Decimal | None


@dataclass(frozen=True)
class Verdict:
    passed: bool
    fail_reasons: tuple[str, ...]
    score: Decimal | None
    detail: dict = field(default_factory=dict)


def _dec(value) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None
    return result if result.is_finite() else None


def _series(raw) -> list[tuple[int, Decimal]] | None:
    """[[time_ms, "value"], ...] sorted by time; None if malformed."""
    if not isinstance(raw, list):
        return None
    points = []
    for item in raw:
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            return None
        ts, value = item
        if isinstance(ts, bool) or not isinstance(ts, int) or ts < 0:
            return None
        number = _dec(value)
        if number is None:
            return None
        points.append((ts, number))
    points.sort(key=lambda point: point[0])
    return points


def _window(payload, name: str):
    if not isinstance(payload, list):
        return None
    for item in payload:
        if (isinstance(item, (list, tuple)) and len(item) == 2
                and item[0] == name and isinstance(item[1], dict)):
            return item[1]
    return None


def _at_or_before(points, ts: int):
    best = None
    for point in points:
        if point[0] <= ts:
            best = point
        else:
            break
    return best


def portfolio_metrics(payload, *, now_ms: int) -> PortfolioMetrics:
    """Measure history, 30/90-day PnL, 90-day return and drawdown.

    PnL comes from Hyperliquid's ``pnlHistory`` (deposits and withdrawals are
    not PnL). The 90-day equity curve is the account value at the start of the
    window plus the PnL made since, so transfers cannot fake a drawdown.
    """
    month = _window(payload, "month")
    all_time = _window(payload, "allTime")
    month_pnl = _series(month.get("pnlHistory")) if month else None
    values = _series(all_time.get("accountValueHistory")) if all_time else None
    pnls = _series(all_time.get("pnlHistory")) if all_time else None

    pnl_30d = None
    if month_pnl:
        pnl_30d = month_pnl[-1][1] - month_pnl[0][1]

    history_days = None
    if values and pnls:
        active = [ts for ts, value in values if value != 0]
        active += [ts for ts, value in pnls if value != 0]
        if active:
            history_days = max(0, (now_ms - min(active)) // DAY_MS)

    pnl_90d = return_90d = drawdown = None
    if values and pnls:
        cutoff = now_ms - WINDOW_DAYS * DAY_MS
        start_pnl = _at_or_before(pnls, cutoff)
        start_value = _at_or_before(values, cutoff)
        if start_pnl is not None and start_value is not None:
            pnl_90d = pnls[-1][1] - start_pnl[1]
            base = start_value[1]
            if base >= MIN_BASE_EQUITY_USD:
                return_90d = pnl_90d / base * HUNDRED
                peak = base
                worst = Decimal(0)
                for ts, pnl in pnls:
                    if ts < start_pnl[0]:
                        continue
                    equity = base + (pnl - start_pnl[1])
                    if equity > peak:
                        peak = equity
                    if peak > 0:
                        worst = max(worst, (peak - equity) / peak * HUNDRED)
                drawdown = worst
            if return_90d is not None and abs(return_90d) >= MAX_STORED_PCT:
                return_90d = drawdown = None
            if drawdown is not None and drawdown >= MAX_STORED_PCT:
                return_90d = drawdown = None
    return PortfolioMetrics(history_days, pnl_30d, pnl_90d, return_90d, drawdown)


def fill_metrics(fills: list[dict], *, truncated: bool) -> FillMetrics:
    """Rhythm and gain concentration from raw Hyperliquid fills (90 days).

    Fills of one order (same ``oid``) are one trade. ``truncated`` means the
    page limit was hit: the trader is too active to measure and to copy.
    """
    count = len(fills)
    if truncated:
        return FillMetrics(count, True, None, None)
    per_day = Decimal(count) / Decimal(WINDOW_DAYS)
    by_order: dict[object, Decimal] = defaultdict(Decimal)
    for fill in fills:
        raw = fill.get("raw", fill)
        pnl = _dec(raw.get("closedPnl"))
        if pnl is None:
            return FillMetrics(count, False, per_day, None)
        by_order[raw.get("oid", raw.get("hash"))] += pnl
    gains = [value for value in by_order.values() if value > 0]
    total = sum(gains, Decimal(0))
    share = (max(gains) / total * HUNDRED) if total > 0 else None
    return FillMetrics(count, False, per_day, share)


def portfolio_failures(m: PortfolioMetrics) -> list[str]:
    reasons = []
    if m.history_days is None or m.history_days < MIN_HISTORY_DAYS:
        reasons.append("history_under_90_days")
    if m.pnl_30d is None or m.pnl_30d <= 0:
        reasons.append("pnl_30d_not_positive")
    if m.pnl_90d is None or m.pnl_90d <= 0:
        reasons.append("pnl_90d_not_positive")
    if m.max_drawdown_pct is None or m.max_drawdown_pct > MAX_DRAWDOWN_PCT:
        reasons.append("drawdown_over_35_pct")
    if m.return_90d_pct is None:
        reasons.append("return_90d_unmeasurable")
    return reasons


def fill_failures(f: FillMetrics) -> list[str]:
    reasons = []
    if f.truncated or f.fills_per_day is None or f.fills_per_day > MAX_FILLS_PER_DAY:
        reasons.append("rhythm_not_copyable")
    if f.top_trade_share_pct is None or f.top_trade_share_pct > MAX_TOP_TRADE_SHARE_PCT:
        reasons.append("gains_concentrated")
    return reasons


def score(m: PortfolioMetrics) -> Decimal:
    return m.return_90d_pct - DRAWDOWN_WEIGHT * m.max_drawdown_pct


def verdict(m: PortfolioMetrics, f: FillMetrics | None) -> Verdict:
    """PASS only when every filter is measured and passes."""
    reasons = portfolio_failures(m)
    if f is None:
        if not reasons:
            reasons.append("fills_unmeasured")
    else:
        reasons += fill_failures(f)
    if reasons:
        return Verdict(False, tuple(reasons), None)
    return Verdict(True, (), score(m))


def rank_key(base_score: Decimal, *, owner_follows: bool, is_member: bool) -> Decimal:
    """Owner follows get a bonus; current members a small stickiness bonus so
    near-equal scores do not cause churn."""
    return (base_score + (OWNER_FOLLOW_BONUS if owner_follows else 0)
            + (MEMBER_STICKINESS if is_member else 0))
