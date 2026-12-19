"""Shadow evidence (Prompt 3 Sections 54-57). Read-only. SHADOW ONLY.

Everything here is computed from stored rows (decisions, source events,
pending entries, the B4 executor's fills and ledger) and an optional market
snapshot. Nothing is written and no decision is ever changed afterwards
(Section 54).

- ``counterfactuals``: what rejected or canceled NEW OPENs would have done,
  compared with what was copied. Hypothetical, gross, costs excluded.
- ``copy_fidelity``: how faithfully Shadow replicated the source traders.
  Copy Fidelity is NOT profitability (Section 55).
- ``performance``: simulated P&L, costs, wins and losses, drawdown, duration,
  capital use and opportunity counts, always labelled SIMULATED (Section 56).
- ``copyability_evidence``: Shadow evidence about one trader, recorded with
  each NEW OPEN decision (Section 57). It is not Mainnet proof and does not
  change the Copyability score until a weighting is approved.

Missing data is reported as None or as an explicit count, never replaced by a
favourable value.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import text

from app.decision.evidence import Attribution, MarketSnapshot, positive
from app.decision.shadow_fill import COST_QUANTUM

ZERO = Decimal(0)
SIMULATED = "SIMULATED"
HYPOTHETICAL = "HYPOTHETICAL"
NOT_MAINNET_PROOF = "SHADOW_EVIDENCE_NOT_MAINNET_PROOF"
MISSED_EVENT_GRACE = timedelta(seconds=30)
EPOCH = datetime(2000, 1, 1).astimezone()
CANCELED_ENTRY = "CANCELED_ENTRY"


def _text(value) -> str | None:
    return None if value is None else str(value)


def _avg(values: list[Decimal]) -> Decimal | None:
    return sum(values, ZERO) / len(values) if values else None


def _rate(part: int, total: int) -> Decimal | None:
    return Decimal(part) / Decimal(total) if total else None


def _seconds(delta: timedelta) -> Decimal:
    return Decimal(str(delta.total_seconds()))


def _since(since: datetime | None) -> datetime:
    return since or EPOCH


# --------------------------------------------------------------------------
# Pure helpers
# --------------------------------------------------------------------------


def max_drawdown(steps: list[Decimal]) -> Decimal:
    """Largest fall of the running total from its previous peak (start 0)."""
    total = peak = worst = ZERO
    for step in steps:
        total += step
        peak = max(peak, total)
        worst = max(worst, peak - total)
    return worst


def hypothetical_pnl(direction: str, entry: Decimal, exit_price: Decimal,
                     notional: Decimal) -> Decimal:
    move = ((exit_price - entry) / entry * notional).quantize(COST_QUANTUM)
    return move if direction == "LONG" else -move


@dataclass(frozen=True)
class Outcome:
    wins: int = 0
    losses: int = 0
    flat: int = 0
    unknown: int = 0

    def add(self, net: Decimal | None) -> Outcome:
        if net is None:
            return Outcome(self.wins, self.losses, self.flat, self.unknown + 1)
        if net > 0:
            return Outcome(self.wins + 1, self.losses, self.flat, self.unknown)
        if net < 0:
            return Outcome(self.wins, self.losses + 1, self.flat, self.unknown)
        return Outcome(self.wins, self.losses, self.flat + 1, self.unknown)


# --------------------------------------------------------------------------
# Section 55: Copy Fidelity
# --------------------------------------------------------------------------


def _wallet_filter(alias: str, wallet: str | None) -> str:
    return "" if wallet is None else f" AND {alias}.source_wallet = :wallet"


def copy_fidelity(connection, owner_id: str, *, since: datetime | None,
                  now: datetime, wallet: str | None = None) -> dict[str, Any]:
    params = {"owner": owner_id, "since": _since(since), "wallet": wallet,
              "settled": now - MISSED_EVENT_GRACE}
    start = connection.execute(
        text("SELECT min(effective_from) FROM capital_configurations "
             "WHERE owner_id = :owner"), params).scalar_one()
    intents = connection.execute(text(f"""
        SELECT i.execution_intent_id, i.normalized_event_type AS action,
               i.decision_outcome, i.requested_notional,
               i.t0_source_event_at AS t0, i.t1_detected_at AS t1,
               i.decision_detail -> 'attribution' -> 'before' AS before,
               f.notional AS filled, f.simulated_execution_at AS filled_at,
               EXISTS (SELECT 1 FROM shadow_mapping_events e
                       WHERE e.execution_intent_id = i.execution_intent_id)
                   AS mirrored
        FROM execution_intents i
        JOIN capital_configurations c ON c.id = i.capital_configuration_id
        LEFT JOIN shadow_fills f ON f.execution_intent_id = i.execution_intent_id
        WHERE c.owner_id = :owner AND i.parent_intent_id IS NULL
          AND i.t2_decided_at >= :since {_wallet_filter('i', wallet)}
    """), params).all()
    executed_opens = connection.execute(text(f"""
        SELECT f.simulated_execution_at - p.t0_source_event_at AS divergence
        FROM shadow_fills f
        JOIN execution_intents c ON c.execution_intent_id = f.execution_intent_id
        JOIN execution_intents p ON p.execution_intent_id = c.parent_intent_id
        WHERE f.owner_id = :owner AND f.action = 'OPEN'
          AND f.simulated_execution_at >= :since
          AND p.t0_source_event_at IS NOT NULL {_wallet_filter('p', wallet)}
    """), params).scalars().all()
    missed = 0
    if start is not None:
        missed = connection.execute(text("""
            SELECT count(*) FROM trader_position_events e
            WHERE e.created_at >= GREATEST(:since, :start)
              AND e.created_at <= :settled
              AND (CAST(:wallet AS text) IS NULL
                   OR lower(e.wallet_address) = :wallet)
              AND (EXISTS (SELECT 1 FROM trader_watchlist w
                           WHERE w.owner_id = :owner
                             AND w.trader_candidate_id = e.trader_candidate_id)
                   OR EXISTS (SELECT 1 FROM execution_intents p
                              JOIN capital_configurations c
                                ON c.id = p.capital_configuration_id
                              WHERE c.owner_id = :owner
                                AND p.source_wallet = lower(e.wallet_address)))
              AND NOT EXISTS (SELECT 1 FROM execution_intents d
                              WHERE d.source_event_id = e.id
                                AND d.parent_intent_id IS NULL)
        """), {**params, "start": start}).scalar_one()
    duplicates = connection.execute(text(f"""
        SELECT (SELECT count(*) FROM (
                    SELECT 1 FROM execution_intents i
                    JOIN capital_configurations c
                      ON c.id = i.capital_configuration_id
                    WHERE c.owner_id = :owner AND i.parent_intent_id IS NULL
                      AND i.t2_decided_at >= :since {_wallet_filter('i', wallet)}
                    GROUP BY i.source_event_id, i.normalized_event_type
                    HAVING count(*) > 1) d)
             + (SELECT count(*) FROM (
                    SELECT 1 FROM shadow_fills f
                    WHERE f.owner_id = :owner AND f.simulated_execution_at >= :since
                    GROUP BY f.execution_intent_id HAVING count(*) > 1) g)
    """), params).scalar_one()
    checks = connection.execute(text(f"""
        SELECT count(*) AS total,
               count(*) FILTER (WHERE r.result = 'MATCHED') AS matched
        FROM shadow_reconciliations r
        JOIN shadow_position_mappings m ON m.mapping_id = r.mapping_id
        WHERE r.owner_id = :owner AND r.created_at >= :since
              {_wallet_filter('m', wallet)}
    """), params).one()

    detection = [_seconds(r.t1 - r.t0) for r in intents if r.t0 is not None]
    sync: dict[str, dict[str, Any]] = {}
    divergences = []
    for action in ("INCREASE", "REDUCE", "FULL_CLOSE"):
        # Only events the engine decided to mirror: a rejected increase
        # (a cap held) is expected to leave the ledger unchanged.
        mapped = [r for r in intents if r.action == action and r.before
                  and r.decision_outcome != "REJECTED"]
        mirrored = [r for r in mapped if r.mirrored]
        sync[action] = {"mapped_events": len(mapped), "mirrored": len(mirrored),
                        "rate": _text(_rate(len(mirrored), len(mapped)))}
        if action != "FULL_CLOSE":
            divergences += [
                abs((r.filled or ZERO) - r.requested_notional) / r.requested_notional
                for r in mapped if r.requested_notional and r.requested_notional > 0
            ]
    timing = [_seconds(d) for d in executed_opens]
    return {
        "label": "COPY_FIDELITY_NOT_PROFITABILITY",
        "source_event_detection": {
            "decided_events": len(intents),
            "missed_events": missed,
            "avg_detection_delay_seconds": _text(_avg(detection)),
            "max_detection_delay_seconds": _text(max(detection, default=None)),
        },
        "entry_timing_divergence": {
            "executed_opens": len(timing),
            "avg_seconds": _text(_avg(timing)),
            "max_seconds": _text(max(timing, default=None)),
        },
        "sizing_divergence": {
            "measured": len(divergences),
            "avg_share": _text(_avg(divergences)),
        },
        "increase_sync": sync["INCREASE"],
        "reduce_sync": sync["REDUCE"],
        "full_close_sync": sync["FULL_CLOSE"],
        "duplicate_events": duplicates,
        "mapping_consistency": {
            "reconciliations": checks.total,
            "matched": checks.matched,
            "rate": _text(_rate(checks.matched, checks.total)),
        },
    }


# --------------------------------------------------------------------------
# Section 56: Shadow performance
# --------------------------------------------------------------------------


def _open_mappings(connection, owner_id: str):
    return connection.execute(text("""
        SELECT m.source_wallet, m.source_asset AS asset, m.source_direction,
               e.attribution_size, e.attribution_notional, e.entry_price,
               e.deferred_notional
        FROM shadow_position_mappings m
        JOIN LATERAL (SELECT * FROM shadow_mapping_events e
                      WHERE e.mapping_id = m.mapping_id
                      ORDER BY e.sequence DESC LIMIT 1) e ON true
        WHERE m.owner_id = :owner AND e.mapping_status <> 'CLOSED'
    """), {"owner": owner_id}).all()


def _unrealized(mappings, market: MarketSnapshot | None) -> Decimal | None:
    total = ZERO
    for m in mappings:
        price = market.price(m.asset) if market else None
        if price is None or m.entry_price is None:
            return None
        total += Attribution(m.source_direction, m.attribution_size,
                             m.attribution_notional, m.entry_price).pnl(price)
    return total


def performance(connection, owner_id: str, *, since: datetime | None,
                now: datetime, market: MarketSnapshot | None,
                authorized_capital: Decimal | None) -> dict[str, Any]:
    params = {"owner": owner_id, "since": _since(since)}
    fills = connection.execute(text("""
        SELECT action, price_status, realized_pnl_gross, fee_usd, slippage_usd
        FROM shadow_fills WHERE owner_id = :owner
          AND simulated_execution_at >= :since ORDER BY sequence
    """), params).all()
    known = [f for f in fills if f.price_status == "KNOWN"]
    realized = sum((f.realized_pnl_gross or ZERO for f in known), ZERO)
    fees = sum((f.fee_usd for f in known), ZERO)
    slippage = sum((f.slippage_usd for f in known), ZERO)
    unknown_exits = sum(
        1 for f in fills
        if f.price_status == "UNKNOWN" and f.action in ("REDUCE", "FULL_CLOSE")
    )
    steps = [(f.realized_pnl_gross or ZERO) - f.fee_usd - f.slippage_usd
             for f in known]
    mappings = _open_mappings(connection, owner_id)
    unrealized = _unrealized(mappings, market)
    outcome = Outcome()
    for row in connection.execute(text("""
        SELECT bool_or(f.price_status = 'UNKNOWN'
                       AND f.action IN ('REDUCE','FULL_CLOSE')) AS unknown,
               sum(COALESCE(f.realized_pnl_gross, 0) - COALESCE(f.fee_usd, 0)
                   - COALESCE(f.slippage_usd, 0)) AS net
        FROM shadow_mapping_events e
        JOIN shadow_fills f ON f.mapping_id = e.mapping_id
        WHERE e.owner_id = :owner AND e.mapping_status = 'CLOSED'
          AND e.created_at >= :since
        GROUP BY e.mapping_id
    """), params):
        outcome = outcome.add(None if row.unknown else row.net)
    durations = [_seconds(r.closed - r.opened) for r in connection.execute(text("""
        SELECT p.opened_at AS opened, e.created_at AS closed
        FROM shadow_positions p
        JOIN shadow_position_events e ON e.position_id = p.position_id
        WHERE p.owner_id = :owner AND e.status = 'CLOSED_CONFIRMED'
          AND e.created_at >= :since
    """), params)]
    opportunities = connection.execute(text("""
        SELECT count(*) AS total,
               count(*) FILTER (WHERE i.decision_outcome = 'REJECTED') AS rejected
        FROM execution_intents i
        JOIN capital_configurations c ON c.id = i.capital_configuration_id
        WHERE c.owner_id = :owner AND i.parent_intent_id IS NULL
          AND i.normalized_event_type = 'OPEN' AND i.t2_decided_at >= :since
    """), params).one()
    entries = connection.execute(text("""
        SELECT count(*) FILTER (WHERE t.status = 'EXECUTED_SHADOW') AS executed,
               count(*) FILTER (WHERE t.status <> 'EXECUTED_SHADOW') AS canceled
        FROM shadow_pending_entry_events t
        WHERE t.owner_id = :owner AND t.status <> 'USER_OVERRIDE_RECEIVED'
          AND t.created_at >= :since
    """), params).one()
    gross_open = sum((m.attribution_notional for m in mappings), ZERO)
    drawdown = max_drawdown(steps)
    net_realized = realized - fees - slippage
    return {
        "label": SIMULATED,
        "gross_realized_pnl": _text(realized),
        "unrealized_pnl": _text(unrealized),
        "gross_simulated_pnl": _text(None if unrealized is None
                                     else realized + unrealized),
        "estimated_fees": _text(fees),
        "estimated_slippage": _text(slippage),
        "net_realized_pnl": _text(net_realized),
        "net_simulated_pnl": _text(None if unrealized is None
                                   else net_realized + unrealized),
        "exits_without_price": unknown_exits,
        "wins": outcome.wins,
        "losses": outcome.losses,
        "flat": outcome.flat,
        "outcome_unknown": outcome.unknown,
        "max_drawdown": _text(drawdown),
        "max_drawdown_share": _text(drawdown / authorized_capital
                                    if authorized_capital else None),
        "avg_position_duration_seconds": _text(_avg(durations)),
        "closed_positions": len(durations),
        "capital_utilization": _text(gross_open / authorized_capital
                                     if authorized_capital else None),
        "opportunity_count": opportunities.total,
        "rejected_opportunity_count": opportunities.rejected,
        "executed_entries": entries.executed,
        "canceled_entries": entries.canceled,
        "copy_fidelity": copy_fidelity(connection, owner_id, since=since, now=now),
    }


# --------------------------------------------------------------------------
# Section 54: counterfactual tracking
# --------------------------------------------------------------------------


def counterfactuals(connection, owner_id: str, *, since: datetime | None,
                    market: MarketSnapshot | None) -> dict[str, Any]:
    rows = connection.execute(text("""
        SELECT i.execution_intent_id, i.source_event_id, i.source_wallet, i.asset,
               i.direction, i.base_unit AS notional, i.t0_source_event_at AS t0,
               i.t2_decided_at, i.decision_outcome, i.reject_reason_code,
               i.decision_detail ->> 'current_price' AS current_price,
               i.decision_detail ->> 'source_price' AS source_price,
               t.status AS entry_status, e.trader_candidate_id
        FROM execution_intents i
        JOIN capital_configurations c ON c.id = i.capital_configuration_id
        JOIN trader_position_events e ON e.id = i.source_event_id
        LEFT JOIN shadow_pending_entries p
               ON p.execution_intent_id = i.execution_intent_id
        LEFT JOIN shadow_pending_entry_events t
               ON t.pending_entry_id = p.pending_entry_id
              AND t.status <> 'USER_OVERRIDE_RECEIVED'
        WHERE c.owner_id = :owner AND i.parent_intent_id IS NULL
          AND i.normalized_event_type = 'OPEN' AND i.t2_decided_at >= :since
          AND (i.decision_outcome = 'REJECTED'
               OR (t.status IS NOT NULL AND t.status <> 'EXECUTED_SHADOW'))
        ORDER BY i.decision_sequence
    """), {"owner": owner_id, "since": _since(since)}).all()
    items, totals = [], {"count": 0, "known": 0, "hypothetical_gross": ZERO}
    for row in rows:
        entry = positive(row.current_price) or positive(row.source_price)
        exit_event = connection.execute(text("""
            SELECT detected_price, COALESCE(source_event_at, observed_at) AS at
            FROM trader_position_events
            WHERE trader_candidate_id = :c AND asset = :a
              AND event_type IN ('FULL_CLOSE', 'REVERSAL')
              AND COALESCE(source_event_at, observed_at)
                  > COALESCE(CAST(:t0 AS timestamptz), :t2)
            ORDER BY COALESCE(source_event_at, observed_at), created_at LIMIT 1
        """), {"c": row.trader_candidate_id, "a": row.asset, "t0": row.t0,
               "t2": row.t2_decided_at}).one_or_none()
        if exit_event is not None:
            exit_price = positive(exit_event.detected_price)
            status = "CLOSED_OBSERVED" if exit_price else "CLOSED_PRICE_UNKNOWN"
        else:
            exit_price = market.price(row.asset) if market else None
            status = "OPEN_MARKED" if exit_price else "OPEN_PRICE_UNKNOWN"
        pnl = None
        if entry is not None and exit_price is not None:
            pnl = hypothetical_pnl(row.direction, entry, exit_price, row.notional)
            totals["known"] += 1
            totals["hypothetical_gross"] += pnl
        totals["count"] += 1
        items.append({
            "execution_intent_id": str(row.execution_intent_id),
            "trader_wallet": row.source_wallet,
            "asset": row.asset,
            "direction": row.direction,
            "outcome": "REJECTED" if row.decision_outcome == "REJECTED"
            else CANCELED_ENTRY,
            "reason": row.reject_reason_code or row.entry_status,
            "hypothetical_entry_price": _text(entry),
            "hypothetical_notional": _text(row.notional),
            "status": status,
            "observed_exit_price": _text(exit_price),
            "hypothetical_gross_pnl": _text(pnl),
        })
    copied = connection.execute(text("""
        SELECT count(DISTINCT mapping_id) AS count,
               COALESCE(sum(realized_pnl_gross), 0) AS realized
        FROM shadow_fills WHERE owner_id = :owner
          AND simulated_execution_at >= :since
    """), {"owner": owner_id, "since": _since(since)}).one()
    unrealized = _unrealized(_open_mappings(connection, owner_id), market)
    return {
        "label": HYPOTHETICAL,
        "costs_included": False,
        "rejected": {
            "count": totals["count"],
            "priced": totals["known"],
            "hypothetical_gross_pnl": _text(totals["hypothetical_gross"]),
        },
        "copied": {
            "mappings": copied.count,
            "gross_realized_pnl": _text(copied.realized),
            "unrealized_pnl": _text(unrealized),
        },
        "items": items,
    }


# --------------------------------------------------------------------------
# Section 57: Copyability evidence from Shadow
# --------------------------------------------------------------------------


def copyability_evidence(connection, owner_id: str, wallet: str, *, now: datetime,
                         window_days: int) -> dict[str, Any]:
    since = now - timedelta(days=window_days)
    params = {"owner": owner_id, "wallet": wallet, "since": since, "now": now}
    fidelity = copy_fidelity(connection, owner_id, since=since, now=now,
                             wallet=wallet)
    opens = connection.execute(text("""
        SELECT count(*) AS total,
               count(*) FILTER (WHERE CAST(i.decision_detail ->> 'base_unit_executable'
                                           AS boolean)) AS executable,
               avg(CAST(i.decision_detail ->> 'adverse_bps' AS numeric))
                   AS adverse_bps
        FROM execution_intents i
        JOIN capital_configurations c ON c.id = i.capital_configuration_id
        WHERE c.owner_id = :owner AND i.source_wallet = :wallet
          AND i.parent_intent_id IS NULL AND i.normalized_event_type = 'OPEN'
          AND i.t2_decided_at >= :since AND i.t2_decided_at < :now
    """), params).one()
    events = connection.execute(text("""
        SELECT count(*) AS total,
               count(*) FILTER (WHERE event_type IN ('INCREASE','REDUCE'))
                   AS size_changes,
               count(*) FILTER (WHERE event_type IN ('OPEN','REVERSAL')) AS starts
        FROM trader_position_events
        WHERE lower(wallet_address) = :wallet
          AND COALESCE(source_event_at, observed_at) BETWEEN :since AND :now
    """), params).one()
    slippage = connection.execute(text("""
        SELECT avg(f.slippage_bps) AS avg_bps, max(f.slippage_bps) AS max_bps,
               count(*) AS fills
        FROM shadow_fills f
        JOIN shadow_position_mappings m ON m.mapping_id = f.mapping_id
        WHERE f.owner_id = :owner AND m.source_wallet = :wallet
          AND f.price_status = 'KNOWN' AND f.simulated_execution_at >= :since
          AND f.simulated_execution_at < :now
    """), params).one()
    detection = fidelity["source_event_detection"]
    return {
        "label": NOT_MAINNET_PROOF,
        "applied_to_score": False,
        "window_days": window_days,
        "detection_quality": {
            "avg_detection_delay_seconds": detection["avg_detection_delay_seconds"],
            "missed_events": detection["missed_events"],
        },
        "event_frequency_per_day": _text(Decimal(events.total) / window_days),
        "entry_deterioration_avg_bps": _text(opens.adverse_bps),
        "lifecycle_complexity_size_changes_per_position": _text(
            Decimal(events.size_changes) / events.starts if events.starts else None
        ),
        "small_unit_feasibility": _text(_rate(opens.executable, opens.total)),
        "shadow_mapping_reliability": fidelity["mapping_consistency"]["rate"],
        "slippage_sensitivity": {
            "fills": slippage.fills,
            "avg_bps": _text(slippage.avg_bps),
            "max_bps": _text(slippage.max_bps),
        },
    }
