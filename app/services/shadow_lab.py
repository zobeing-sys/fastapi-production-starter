"""Shadow Lab summary and Shadow performance (contract 3.3 and 3.9). Read-only.

Prompt 3 Sections 52, 56, 58 and 61. Every value comes from stored rows, the
Day-1 Global Health evaluation (the same evidence that gates new Shadow risk)
or an optional market snapshot. Nothing is recomputed by Base44 and nothing is
written here. Performance is always labelled SIMULATED; Copy Fidelity is
reported apart from P&L. Missing data is null, never a favourable value.

SHADOW ONLY. NO TRADING.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import ROUND_DOWN, ROUND_FLOOR, Decimal
from typing import Any

from sqlalchemy import text

from app.core.shadow_api import iso_utc
from app.decision import reasons as R
from app.decision.alerts import alert_summary
from app.decision.capital_store import current_capital_configuration
from app.decision.evidence import MarketSnapshot, load_exposure
from app.decision.policy import CapitalPolicy, RiskPolicy
from app.decision.shadow_evidence import counterfactuals, performance
from app.decision.shadow_ledger import reserve_status, reserve_usage
from app.decision.versions import RISK_POLICY_VERSION
from app.services.feed_freshness import DAY1_REQUIRED_FEED_CLASSES, FRESH

CENT = Decimal("0.01")
ZERO = Decimal(0)
SIMULATED = "SIMULATED"
WINDOWS = {"today_utc": None, "7d": timedelta(days=7), "30d": timedelta(days=30),
           "all": None}
DEFAULT_WINDOW = "all"
MARKET_CACHE_SECONDS = 15

HealthProvider = Callable[[Any, datetime], dict]
MarketProvider = Callable[[], MarketSnapshot | None]

# Primary OPEN reject codes (Section 53) counted by the Shadow Lab (Section 58).
ELIGIBLE_REJECTS = (R.OPPORTUNITY_NOT_SELECTED, R.CONCENTRATION_LIMIT,
                    R.CAPITAL_UNAVAILABLE, "UNIT_TOO_SMALL", R.RISK_BLOCKED)
ASSET_RISK_REJECTS = (R.ASSET_RISK_BLOCKED, R.ASSET_RISK_HIGH, R.ASSET_RISK_UNKNOWN,
                      R.ASSET_RISK_CAUTION)
RISK_REJECTS = (R.RISK_BLOCKED, R.CAPITAL_UNAVAILABLE)


class InvalidWindow(ValueError):
    pass


def money(value) -> str | None:
    """Cents. Gains are rounded down and losses away from zero (never flattering)."""
    if value is None:
        return None
    value = Decimal(value)
    return str(value.quantize(CENT, ROUND_FLOOR if value < 0 else ROUND_DOWN))


def _share(value) -> str | None:
    return None if value is None else str(Decimal(value).normalize())


def utc_midnight(now: datetime) -> datetime:
    return now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)


def window_start(window: str, now: datetime) -> datetime | None:
    if window not in WINDOWS:
        raise InvalidWindow(window)
    if window == "today_utc":
        return utc_midnight(now)
    span = WINDOWS[window]
    return None if span is None else now - span


def parse_window(items: list[tuple[str, str]]) -> str:
    values = [value for name, value in items if name == "window"]
    if len(values) > 1:
        raise InvalidWindow("window")
    window = values[0] if values and values[0] != "" else DEFAULT_WINDOW
    if window not in WINDOWS:
        raise InvalidWindow("window")
    return window


# --------------------------------------------------------------------------
# Market snapshot for unrealized P&L (optional, cached, never required)
# --------------------------------------------------------------------------


class CachedMarket:
    """At most one public snapshot request per ``ttl`` seconds; None on failure."""

    def __init__(self, fetch: Callable[[], MarketSnapshot],
                 ttl: float = MARKET_CACHE_SECONDS):
        self._fetch, self._ttl = fetch, ttl
        self._value: MarketSnapshot | None = None
        self._at = float("-inf")

    def __call__(self) -> MarketSnapshot | None:
        if time.monotonic() - self._at < self._ttl:
            return self._value
        try:
            self._value = self._fetch()
        except Exception:
            self._value = None  # unrealized P&L is then reported as null
        self._at = time.monotonic()
        return self._value


# --------------------------------------------------------------------------
# 3.1 capital block (shared with B2)
# --------------------------------------------------------------------------


def capital_data(connection, owner_id: str) -> dict[str, Any] | None:
    current = current_capital_configuration(connection, owner_id)
    if current is None:
        return None
    configuration_id, capital = current
    effective_from = connection.execute(
        text("SELECT effective_from FROM capital_configurations WHERE id = :id"),
        {"id": configuration_id},
    ).scalar_one()
    policy = CapitalPolicy()
    return {
        "configuration_id": str(configuration_id),
        "authorized_trading_capital": str(capital.authorized_trading_capital),
        "allocation_mode": capital.allocation_mode,
        "allocation_units": capital.allocation_units,
        "base_unit": str(capital.base_unit),
        "management_reserve": str(capital.management_reserve),
        "normal_capacity": str(capital.normal_capacity),
        "auto_fallback_maximum": str(capital.fallback_maximum),
        "max_simultaneous_positions": capital.max_positions,
        "auto_profile": capital.auto_profile,
        "reserve_auto_use": capital.reserve_auto_use,
        "capital_policy_version": capital.capital_policy_version,
        "risk_policy_version": RISK_POLICY_VERSION,
        "effective_from": iso_utc(effective_from),
        "allowed_allocation_options": [
            {
                "allocation_mode": mode,
                "allocation_units": units,
                "default": mode == policy.default_allocation_mode,
            }
            for mode, units in policy.allocation_units
        ],
    }


# --------------------------------------------------------------------------
# Section 61: health, from the Day-1 Global Health evidence
# --------------------------------------------------------------------------


def _verified(value: str | None, label: str) -> str:
    return label if value == "VERIFIED" else (value or "UNVERIFIED")


def health_block(evidence: dict, *, daily_loss_blocked: bool, no_capital: bool,
                 ) -> dict[str, Any]:
    state = evidence.get("state") or "UNAVAILABLE"
    critical = evidence.get("critical_evidence")
    critical = critical if isinstance(critical, dict) else {}
    feeds = evidence.get("feed_class_status")
    feeds = feeds if isinstance(feeds, dict) else {}
    stale = [feeds.get(name) or "UNVERIFIED" for name in DAY1_REQUIRED_FEED_CLASSES
             if feeds.get(name) != FRESH]
    detail = evidence.get("critical_evidence_detail")
    detail = detail if isinstance(detail, dict) else {}
    source = detail.get("source_state")
    source = source if isinstance(source, dict) else {}
    last_good = (source.get("oldest_success_at")
                 if critical.get("source_state") == "VERIFIED" else None)
    watchdog = evidence.get("watchdog_status")
    if state in ("SAFE_MODE", "UNAVAILABLE"):
        new_risk = "BLOCKED_SAFE_MODE"
    elif state == "REQUIRES_REVIEW":
        new_risk = "BLOCKED_RECONCILIATION"
    elif evidence.get("new_risk_gate") in (None, "BLOCKED"):
        new_risk = "BLOCKED_STALE_SIGNAL"
    elif no_capital:
        new_risk = "BLOCKED_USER"
    elif daily_loss_blocked:
        new_risk = "BLOCKED_RISK_LIMIT"
    else:
        new_risk = "ENABLED"
    return {
        "global_health": state,
        "backend": "OK",
        "database": "OK" if evidence.get("database_status") == "CONNECTED"
        else evidence.get("database_status") or "UNAVAILABLE",
        "hyperliquid_websocket": _verified(critical.get("market_feed"), "LIVE"),
        "source_signal": _verified(critical.get("source_state"), "LIVE"),
        "feed_freshness": FRESH if not stale else stale[0],
        "watchdog": "OK" if watchdog == "CONNECTED" else watchdog or "UNVERIFIED",
        "asset_risk_service": _verified(critical.get("asset_risk"), "AVAILABLE"),
        "clock_health": critical.get("clock") or "UNVERIFIED",
        "reconciliation": evidence.get("reconciliation_state") or "UNVERIFIED",
        "new_shadow_risk": new_risk,
        "last_good_sync": last_good if isinstance(last_good, str) or last_good is None
        else iso_utc(last_good),
        "reasons": list(evidence.get("reasons") or []),
    }


def _daily_loss_blocked(connection, owner_id: str, now: datetime, capital,
                        market: MarketSnapshot | None) -> bool:
    """True only when the day's simulated loss is known and at the limit."""
    loss = load_exposure(connection, owner_id, now).daily_loss(market)
    if loss is None:
        return False  # unknown is reported by the Risk Engine, not claimed here
    limit = capital.authorized_trading_capital * RiskPolicy().daily_loss_pct / 100
    return loss >= limit


# --------------------------------------------------------------------------
# Section 58 blocks
# --------------------------------------------------------------------------


def opportunity_counts(connection, owner_id: str, since: datetime) -> dict[str, Any]:
    row = connection.execute(text("""
        SELECT count(*) AS detected,
               count(*) FILTER (WHERE i.decision_outcome = 'ACCEPTED'
                                   OR i.reject_reason_code = ANY(:eligible))
                   AS eligible,
               count(*) FILTER (WHERE i.decision_outcome = 'ACCEPTED') AS would_copy,
               count(*) FILTER (WHERE i.decision_outcome = 'REJECTED') AS rejected,
               count(*) FILTER (WHERE i.reject_reason_code = 'TOO_LATE') AS too_late,
               count(*) FILTER (WHERE i.reject_reason_code = 'SIGNAL_UNRELIABLE')
                   AS signal_unreliable,
               count(*) FILTER (WHERE i.reject_reason_code = ANY(:asset_risk))
                   AS asset_risk_blocked,
               count(*) FILTER (WHERE i.reject_reason_code = ANY(:risk))
                   AS risk_blocked,
               count(*) FILTER (WHERE i.reject_reason_code = 'CONCENTRATION_LIMIT')
                   AS concentration_blocked,
               count(*) FILTER (WHERE i.reject_reason_code = 'UNIT_TOO_SMALL')
                   AS unit_too_small
        FROM execution_intents i
        JOIN capital_configurations c ON c.id = i.capital_configuration_id
        WHERE c.owner_id = :owner AND i.parent_intent_id IS NULL
          AND i.normalized_event_type = 'OPEN' AND i.t2_decided_at >= :since
    """), {"owner": owner_id, "since": since, "eligible": list(ELIGIBLE_REJECTS),
           "asset_risk": list(ASSET_RISK_REJECTS), "risk": list(RISK_REJECTS)}).one()
    return {"window": "today_utc", **row._asdict()}


def position_block(connection, owner_id: str) -> dict[str, Any]:
    """Open Shadow positions and their current per-trader attribution (B4 ledger)."""
    positions = connection.execute(text("""
        SELECT p.position_id, p.asset, p.direction
        FROM shadow_positions p
        WHERE p.owner_id = :owner AND NOT EXISTS (
            SELECT 1 FROM shadow_position_events e
            WHERE e.position_id = p.position_id
              AND e.status IN ('CLOSED_CONFIRMED', 'EXIT_FAILED_CRITICAL'))
        ORDER BY p.sequence
    """), {"owner": owner_id}).all()
    mappings = connection.execute(text("""
        SELECT DISTINCT ON (m.mapping_id)
               m.position_id, m.source_wallet, p.asset, e.mapping_status,
               e.attribution_notional
        FROM shadow_position_mappings m
        JOIN shadow_positions p ON p.position_id = m.position_id
        JOIN shadow_mapping_events e ON e.mapping_id = m.mapping_id
        WHERE p.owner_id = :owner
        ORDER BY m.mapping_id, e.sequence DESC
    """), {"owner": owner_id}).all()
    open_ids = {row.position_id for row in positions}
    active = [m for m in mappings
              if m.position_id in open_ids and m.mapping_status != "CLOSED"]
    gross: dict[Any, Decimal] = {}
    for mapping in active:
        gross[mapping.position_id] = (gross.get(mapping.position_id, ZERO)
                                      + mapping.attribution_notional)
    return {
        "open_shadow_positions": len(positions),
        "mapped_traders": len({m.source_wallet for m in active}),
        "asset_exposure": [
            {"asset": row.asset, "direction": row.direction,
             "gross_notional": money(gross.get(row.position_id, ZERO))}
            for row in positions
        ],
        "trader_attribution": [
            {"trader_wallet": m.source_wallet, "asset": m.asset,
             "notional": money(m.attribution_notional)}
            for m in sorted(active, key=lambda m: (m.asset, m.source_wallet))
        ],
    }


def fidelity_summary(fidelity: dict[str, Any]) -> dict[str, Any]:
    """One headline value: the share of ledger mutations that reconciled."""
    consistency = fidelity["mapping_consistency"]
    if not consistency["reconciliations"]:
        return {"state": "INSUFFICIENT_DATA", "value": None}
    return {"state": "MEASURED", "value": consistency["rate"]}


def _money_fields(report: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
    return {key: money(report[key]) for key in keys}


PNL_KEYS = ("gross_realized_pnl", "unrealized_pnl", "gross_simulated_pnl",
            "estimated_fees", "estimated_slippage", "net_realized_pnl",
            "net_simulated_pnl", "max_drawdown")


# --------------------------------------------------------------------------
# 3.3 and 3.9
# --------------------------------------------------------------------------


def lab_summary(connection, owner_id: str, now: datetime, *,
                health_provider: HealthProvider,
                market_provider: MarketProvider) -> dict[str, Any]:
    capital = capital_data(connection, owner_id)
    current = current_capital_configuration(connection, owner_id)
    market = market_provider()
    evidence = health_provider(connection, now)
    reserve = None
    if current is not None:
        configuration_id, snapshot = current
        effective_from = connection.execute(
            text("SELECT effective_from FROM capital_configurations WHERE id = :id"),
            {"id": configuration_id}).scalar_one()
        used = reserve_usage(connection, owner_id, effective_from)
        reserve = {
            "used": money(used),
            "available": money(max(ZERO, snapshot.management_reserve - used)),
            "status": reserve_status(snapshot.management_reserve, used),
            "since": iso_utc(effective_from),
        }
    health = health_block(
        evidence,
        daily_loss_blocked=current is not None and _daily_loss_blocked(
            connection, owner_id, now, current[1], market),
        no_capital=current is None,
    )
    report = performance(
        connection, owner_id, since=None, now=now, market=market,
        authorized_capital=None if current is None
        else current[1].authorized_trading_capital)
    return {
        "capital": capital,
        "reserve": reserve,
        "health": health,
        "opportunities": opportunity_counts(connection, owner_id, utc_midnight(now)),
        "positions": position_block(connection, owner_id),
        "performance": {
            "label": SIMULATED,
            "window": "all",
            "gross_pnl": money(report["gross_simulated_pnl"]),
            "estimated_fees": money(report["estimated_fees"]),
            "estimated_slippage": money(report["estimated_slippage"]),
            "net_pnl": money(report["net_simulated_pnl"]),
            "max_drawdown": money(report["max_drawdown"]),
            "unrealized_pnl_status": "KNOWN" if report["unrealized_pnl"] is not None
            else "PRICE_UNAVAILABLE",
            "copy_fidelity": fidelity_summary(report["copy_fidelity"]),
        },
        "alerts": alerts_block(connection, owner_id, utc_midnight(now)),
        "live_eligible": False,
    }


def alerts_block(connection, owner_id: str, since: datetime) -> dict[str, Any]:
    """Section 62 alerts of the UTC day, deduplicated by code."""
    summary = alert_summary(connection, owner_id, since)
    return {
        "window": "today_utc",
        "counts": summary["counts"],
        "items": [
            {"alert_code": item["alert_code"], "severity": item["severity"],
             "occurrences": item["occurrences"],
             "first_at": iso_utc(item["first_at"]),
             "last_at": iso_utc(item["last_at"]),
             "latest_subject": item["latest_subject"]}
            for item in summary["items"]
        ],
    }


def performance_report(connection, owner_id: str, now: datetime, window: str, *,
                       market_provider: MarketProvider) -> dict[str, Any]:
    since = window_start(window, now)
    current = current_capital_configuration(connection, owner_id)
    market = market_provider()
    report = performance(
        connection, owner_id, since=since, now=now, market=market,
        authorized_capital=None if current is None
        else current[1].authorized_trading_capital)
    fidelity = report.pop("copy_fidelity")
    hypothetical = counterfactuals(connection, owner_id, since=since, market=market)
    copied = hypothetical["copied"]
    return {
        "label": SIMULATED,
        "window": window,
        "from": None if since is None else iso_utc(since),
        "to": iso_utc(now),
        "pnl": {
            **_money_fields(report, PNL_KEYS),
            "unrealized_pnl_status": "KNOWN" if report["unrealized_pnl"] is not None
            else "PRICE_UNAVAILABLE",
            "exits_without_price": report["exits_without_price"],
        },
        "outcomes": {key: report[key] for key in
                     ("wins", "losses", "flat", "outcome_unknown", "closed_positions")},
        "max_drawdown_share": _share(report["max_drawdown_share"]),
        "avg_position_duration_seconds":
            _share(report["avg_position_duration_seconds"]),
        "capital_utilization": _share(report["capital_utilization"]),
        "opportunities": {key: report[key] for key in
                          ("opportunity_count", "rejected_opportunity_count",
                           "executed_entries", "canceled_entries")},
        "copy_fidelity": fidelity,
        "counterfactuals": {
            "label": hypothetical["label"],
            "costs_included": hypothetical["costs_included"],
            "rejected": {**hypothetical["rejected"], "hypothetical_gross_pnl":
                         money(hypothetical["rejected"]["hypothetical_gross_pnl"])},
            "copied": {
                **copied,
                "gross_realized_pnl": money(copied["gross_realized_pnl"]),
                "unrealized_pnl": money(copied["unrealized_pnl"]),
            },
        },
        "live_eligible": False,
    }


__all__ = ["CachedMarket", "InvalidWindow", "capital_data", "lab_summary",
           "parse_window", "performance_report"]
