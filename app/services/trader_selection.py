"""Automatic trader selection (Lot 6): evaluate, rank and rotate in Shadow.

The owner gives ONE global authorization (``auto_selection_consents``) in
place of a signed request per trader. With it, and only with it:

1. Evaluation: the Top 100 pool (Nansen discovery) and the owner's follows are
   checked against the validated rule (``app.selection.rule``) from public
   Hyperliquid data, at most once a day per trader, at the lowest request
   priority (P3), a few traders per tick.
2. Reconciliation: the best traders that pass fill the monitoring slots the
   owner's own monitoring leaves free (10 at most). A selected trader is
   followed, monitored and therefore in Shadow.
3. Rotation: a trader that fails or is outranked gets no new Shadow entries
   at once (new-risk pause); its open Shadow positions keep following the
   trader's exits; once none is open, its monitoring is released (and the
   follow removed when automatic selection created it).

Automatic selection only ever changes the traders it placed itself
(``auto_selection_members``). Revoking the authorization winds all of them
down the same way. Nothing here signs, places orders or moves funds.

SHADOW ONLY. NO TRADING.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import uuid4

from sqlalchemy import text

from app.models.trader_follow import PRIMARY_OWNER_ID
from app.selection import rule
from app.services.audit_journal import record_audit
from app.services.hyperliquid_account_state import post_info_request
from app.services.hyperliquid_historical_fills import fetch_user_fills
from app.services.rate_limit_priority import (
    TRADER_SELECTION,
    TRADER_SELECTION_FILLS,
    RateLimitDenied,
    request_priority,
)
from app.services.trader_follow import (
    FollowLimitReachedError,
    follow_trader,
    unfollow_trader,
)
from app.services.trader_watchlist_service import (
    MAX_ACTIVE_WALLETS,
    WatchlistEntryNotFound,
    WatchlistError,
    get_entry,
    get_owner_entries,
    grant_monitoring_consent,
    release_monitoring,
    request_monitoring,
    transition_monitoring,
)

LOG = logging.getLogger("fomocopy.trader_selection")

AUTO_SELECTION_GRANTED = "AUTO_SELECTION_GRANTED"
AUTO_SELECTION_REVOKED = "AUTO_SELECTION_REVOKED"
AUTO_SELECTION_TRADER_SELECTED = "AUTO_SELECTION_TRADER_SELECTED"
AUTO_SELECTION_TRADER_WINDING_DOWN = "AUTO_SELECTION_TRADER_WINDING_DOWN"
AUTO_SELECTION_TRADER_RETIRED = "AUTO_SELECTION_TRADER_RETIRED"

POOL_MAX_AGE = timedelta(hours=48)
REEVALUATE_AFTER = timedelta(hours=24)
RETRY_UNAVAILABLE_AFTER = timedelta(hours=6)
EVALUATION_FRESHNESS = timedelta(hours=36)
EVALUATIONS_PER_TICK = 2
FILL_PAGE_SIZE = 2000
MAX_FILL_PAGES = 5
# A fills page refused because the window is full is retried after a pause
# (the window frees itself within a minute) instead of losing the portfolio
# already read; any other refusal stops the tick.
FILL_RETRY_PAUSE_SECONDS = 15
FILL_RETRY_ATTEMPTS = 6
RETRYABLE_DENIAL = "priority_ceiling_reached"
DATA_UNAVAILABLE = "data_unavailable"


# --- consent ---------------------------------------------------------------


def consent_granted(connection, owner_id: str) -> bool:
    row = connection.execute(text("""
        SELECT granted FROM auto_selection_consents
        WHERE owner_id = :owner ORDER BY sequence DESC LIMIT 1
    """), {"owner": owner_id}).one_or_none()
    return bool(row and row.granted)


def consent_view(connection, owner_id: str) -> dict[str, Any]:
    row = connection.execute(text("""
        SELECT granted, recorded_at FROM auto_selection_consents
        WHERE owner_id = :owner ORDER BY sequence DESC LIMIT 1
    """), {"owner": owner_id}).one_or_none()
    return {"authorized": bool(row and row.granted),
            "changed_at": row.recorded_at.isoformat() if row else None}


def record_consent(connection, owner_id: str, *, granted: bool,
                   actor: str) -> bool:
    """Append a grant / revoke event when the state changes. True if changed."""
    connection.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"fomocopy_auto_selection:{owner_id}"})
    if consent_granted(connection, owner_id) == granted:
        return False
    connection.execute(text("""
        INSERT INTO auto_selection_consents (owner_id, granted, actor)
        VALUES (:owner, :granted, :actor)
    """), {"owner": owner_id, "granted": granted, "actor": actor})
    record_audit(connection,
                 action=AUTO_SELECTION_GRANTED if granted else AUTO_SELECTION_REVOKED,
                 target=f"owner:{owner_id}", actor_type="user", actor_id=owner_id,
                 after={"authorized": granted, "policy_version": rule.POLICY_VERSION,
                        "execution_mode": "SHADOW", "trading": "disabled"})
    return True


# --- pool and evaluation ---------------------------------------------------


def due_candidates(connection, *, now: datetime, limit: int) -> list:
    """Pool traders whose evaluation is missing or older than a day.

    The pool is the recent Nansen Top 100 plus the owner's follows.
    """
    return connection.execute(text("""
        WITH pool AS (
            SELECT c.id, c.wallet_address FROM trader_candidates c
            WHERE c.source = 'nansen' AND c.last_seen_at >= :pool_since
            UNION
            SELECT c.id, c.wallet_address FROM trader_follows f
            JOIN trader_candidates c ON c.id = f.trader_candidate_id
            WHERE f.owner_id = :follow_owner AND f.status = 'FOLLOWED'
        ), latest AS (
            SELECT DISTINCT ON (e.trader_candidate_id)
                   e.trader_candidate_id, e.evaluated_at, e.fail_reasons
            FROM trader_selection_evaluations e
            JOIN pool p ON p.id = e.trader_candidate_id
            ORDER BY e.trader_candidate_id, e.evaluated_at DESC
        )
        SELECT p.id, p.wallet_address, l.evaluated_at FROM pool p
        LEFT JOIN latest l ON l.trader_candidate_id = p.id
        WHERE l.evaluated_at IS NULL
           OR l.evaluated_at < :stale_before
           OR (:unavailable = ANY(l.fail_reasons) AND l.evaluated_at < :retry_before)
        ORDER BY l.evaluated_at NULLS FIRST, p.wallet_address
        LIMIT :limit
    """), {"pool_since": now - POOL_MAX_AGE, "follow_owner": PRIMARY_OWNER_ID,
           "stale_before": now - REEVALUATE_AFTER,
           "retry_before": now - RETRY_UNAVAILABLE_AFTER,
           "unavailable": DATA_UNAVAILABLE, "limit": limit}).all()


def _read_page(wallet: str, cursor: int, fill_reader, sleep) -> list:
    for attempt in range(FILL_RETRY_ATTEMPTS):
        try:
            with request_priority(TRADER_SELECTION_FILLS):
                return fill_reader(wallet, cursor)
        except RateLimitDenied as exc:
            if exc.reason != RETRYABLE_DENIAL or attempt == FILL_RETRY_ATTEMPTS - 1:
                raise
            sleep(FILL_RETRY_PAUSE_SECONDS)
    raise AssertionError("unreachable")


def _fetch_fills(wallet: str, start_ms: int, fill_reader,
                 sleep=time.sleep) -> tuple[list, bool]:
    fills: list = []
    cursor = start_ms
    for _page in range(MAX_FILL_PAGES):
        page = _read_page(wallet, cursor, fill_reader, sleep)
        fills.extend(page)
        if len(page) < FILL_PAGE_SIZE:
            return fills, False
        last = page[-1]
        raw_time = last.get("raw", {}).get("time") if isinstance(last, dict) else None
        if not isinstance(raw_time, int):
            return fills, True
        cursor = raw_time + 1
    return fills, True


@dataclass(frozen=True)
class Evaluation:
    verdict: rule.Verdict
    portfolio: rule.PortfolioMetrics | None
    fills: rule.FillMetrics | None


def evaluate_wallet(wallet: str, *, now_ms: int, info=None,
                    fill_reader=None, sleep=time.sleep) -> Evaluation:
    """Measure one trader. RateLimitDenied propagates (try again later)."""
    info = info or post_info_request
    fill_reader = fill_reader or fetch_user_fills
    try:
        payload = info({"type": "portfolio", "user": wallet})
    except RateLimitDenied:
        raise
    except Exception as exc:  # noqa: BLE001 - recorded as missing data
        LOG.info("Selection portfolio unavailable: %s", type(exc).__name__)
        return Evaluation(rule.Verdict(False, (DATA_UNAVAILABLE,), None), None, None)
    portfolio = rule.portfolio_metrics(payload, now_ms=now_ms)
    if rule.portfolio_failures(portfolio):
        return Evaluation(rule.verdict(portfolio, None), portfolio, None)
    try:
        raw, truncated = _fetch_fills(
            wallet, now_ms - rule.WINDOW_DAYS * rule.DAY_MS, fill_reader, sleep)
    except RateLimitDenied:
        raise
    except Exception as exc:  # noqa: BLE001
        LOG.info("Selection fills unavailable: %s", type(exc).__name__)
        return Evaluation(rule.Verdict(False, (DATA_UNAVAILABLE,), None),
                          portfolio, None)
    fills = rule.fill_metrics(raw, truncated=truncated)
    return Evaluation(rule.verdict(portfolio, fills), portfolio, fills)


def record_evaluation(connection, candidate_id, wallet: str, evaluation: Evaluation,
                      *, now: datetime) -> None:
    p, f, v = evaluation.portfolio, evaluation.fills, evaluation.verdict
    connection.execute(text("""
        INSERT INTO trader_selection_evaluations
            (trader_candidate_id, wallet_address, policy_version, evaluated_at,
             history_days, pnl_30d_usd, pnl_90d_usd, return_90d_pct,
             max_drawdown_pct, top_trade_share_pct, fills_per_day, verdict,
             fail_reasons, score, detail)
        VALUES (:candidate, :wallet, :version, :now, :history, :pnl30, :pnl90,
                :ret90, :dd, :share, :rhythm, :verdict, :reasons, :score,
                CAST(:detail AS jsonb))
    """), {
        "candidate": candidate_id, "wallet": wallet,
        "version": rule.POLICY_VERSION, "now": now,
        "history": p.history_days if p else None,
        "pnl30": p.pnl_30d if p else None, "pnl90": p.pnl_90d if p else None,
        "ret90": p.return_90d_pct if p else None,
        "dd": p.max_drawdown_pct if p else None,
        "share": f.top_trade_share_pct if f else None,
        "rhythm": f.fills_per_day if f else None,
        "verdict": "PASS" if v.passed else "FAIL",
        "reasons": list(v.fail_reasons), "score": v.score,
        "detail": json.dumps({"fills_checked": f is not None,
                              "fills": f.fills if f else 0,
                              "truncated": bool(f and f.truncated)}),
    })


@dataclass
class TickResult:
    evaluated: int = 0
    passed: int = 0
    stopped_reason: str | None = None
    actions: list[str] = field(default_factory=list)


def evaluation_tick(engine, *, now: datetime, limit: int = EVALUATIONS_PER_TICK,
                    info=None, fill_reader=None, sleep=time.sleep) -> TickResult:
    result = TickResult()
    with engine.connect() as connection:
        due = due_candidates(connection, now=now, limit=limit)
    now_ms = int(now.timestamp() * 1000)
    for row in due:
        try:
            with request_priority(TRADER_SELECTION):
                evaluation = evaluate_wallet(row.wallet_address, now_ms=now_ms,
                                             info=info, fill_reader=fill_reader,
                                             sleep=sleep)
        except RateLimitDenied as exc:
            result.stopped_reason = f"rate_limited:{exc.reason}"
            break
        try:
            with engine.begin() as connection:
                record_evaluation(connection, row.id, row.wallet_address,
                                  evaluation, now=now)
        except Exception:  # noqa: BLE001 - one trader never blocks the others
            # Without this, a row that cannot be stored stays due and stops
            # every later tick before reconciliation (seen on 2026-12-23).
            LOG.exception("Trader evaluation not stored; others go on")
            continue
        result.evaluated += 1
        result.passed += int(evaluation.verdict.passed)
    return result


# --- reconciliation --------------------------------------------------------


def _members(session, owner_id: str) -> list:
    return session.execute(text("""
        SELECT member_id, trader_candidate_id, wallet_address, origin, status
        FROM auto_selection_members
        WHERE owner_id = :owner AND status <> 'RETIRED'
        ORDER BY selected_at
    """), {"owner": owner_id}).all()


def _ranking(session, owner_id: str, *, now: datetime, members: dict) -> list:
    rows = session.execute(text("""
        SELECT DISTINCT ON (e.trader_candidate_id)
               e.trader_candidate_id, e.wallet_address, e.evaluation_id,
               e.verdict, e.score, e.evaluated_at
        FROM trader_selection_evaluations e
        JOIN trader_candidates c ON c.id = e.trader_candidate_id
        WHERE e.evaluated_at >= :fresh
          AND ((c.source = 'nansen' AND c.last_seen_at >= :pool_since)
               OR EXISTS (SELECT 1 FROM trader_follows f
                          WHERE f.owner_id = :follow_owner
                            AND f.status = 'FOLLOWED'
                            AND f.trader_candidate_id = c.id))
        ORDER BY e.trader_candidate_id, e.evaluated_at DESC
    """), {"fresh": now - EVALUATION_FRESHNESS, "pool_since": now - POOL_MAX_AGE,
           "follow_owner": PRIMARY_OWNER_ID}).all()
    followed = {r.trader_candidate_id for r in session.execute(text("""
        SELECT trader_candidate_id FROM trader_follows
        WHERE owner_id = :follow_owner AND status = 'FOLLOWED'
    """), {"follow_owner": PRIMARY_OWNER_ID}).all()}
    auto_followed = {m.trader_candidate_id for m in members.values()
                     if m.origin == "AUTO"}
    ranked = []
    for r in rows:
        if r.verdict != "PASS":
            continue
        owner_follows = r.trader_candidate_id in followed - auto_followed
        key = rule.rank_key(Decimal(r.score), owner_follows=owner_follows,
                            is_member=r.trader_candidate_id in members)
        ranked.append((key, r))
    ranked.sort(key=lambda item: (-item[0], item[1].wallet_address))
    return [r for _key, r in ranked]


def _has_open_shadow_position(session, owner_id: str, wallet: str) -> bool:
    return session.execute(text("""
        SELECT EXISTS (
            SELECT 1 FROM shadow_position_mappings m
            JOIN LATERAL (
                SELECT mapping_status FROM shadow_mapping_events e
                WHERE e.mapping_id = m.mapping_id
                ORDER BY e.sequence DESC LIMIT 1
            ) e ON true
            WHERE m.owner_id = :owner AND m.source_wallet = :wallet
              AND e.mapping_status <> 'CLOSED')
    """), {"owner": owner_id, "wallet": wallet}).scalar_one()


def _set_pause(session, owner_id: str, candidate_id, wallet: str,
               paused: bool) -> None:
    session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"fomocopy_shadow_api_v1:{owner_id}"})
    current = session.execute(text("""
        SELECT new_risk_paused FROM shadow_trader_pause_events
        WHERE owner_id = :owner AND trader_candidate_id = :candidate
        ORDER BY sequence DESC LIMIT 1
    """), {"owner": owner_id, "candidate": candidate_id}).scalar_one_or_none()
    if bool(current) == paused:
        return
    session.execute(text("""
        INSERT INTO shadow_trader_pause_events
            (owner_id, trader_candidate_id, new_risk_paused, client_request_id)
        VALUES (:owner, :candidate, :paused, :request_id)
    """), {"owner": owner_id, "candidate": candidate_id, "paused": paused,
           "request_id": uuid4()})
    record_audit(session,
                 action=("SHADOW_TRADER_NEW_RISK_PAUSED" if paused
                         else "SHADOW_TRADER_NEW_RISK_RESUMED"),
                 target=wallet,
                 after={"new_risk_paused": paused, "by": "auto_selection",
                        "execution_mode": "SHADOW", "trading": "disabled"})


def _audit_member(session, action: str, wallet: str, **after) -> None:
    record_audit(session, action=action, target=wallet,
                 after={**after, "policy_version": rule.POLICY_VERSION,
                        "execution_mode": "SHADOW", "trading": "disabled"})


def _retire(session, owner_id: str, member, reason: str, now: datetime) -> None:
    if member.origin == "AUTO":
        unfollow_trader(session, member.wallet_address, monitoring_owner_id=owner_id)
    else:
        try:
            release_monitoring(session, owner_id=owner_id,
                               wallet=member.wallet_address)
        except WatchlistEntryNotFound:
            pass
    session.execute(text("""
        UPDATE auto_selection_members
        SET status = 'RETIRED', retired_at = :now,
            retire_reason = COALESCE(retire_reason, :reason)
        WHERE member_id = :id
    """), {"now": now, "reason": reason, "id": member.member_id})
    _audit_member(session, AUTO_SELECTION_TRADER_RETIRED, member.wallet_address,
                  reason=reason)


def _wind_down(session, owner_id: str, member, reason: str, now: datetime) -> str:
    _set_pause(session, owner_id, member.trader_candidate_id,
               member.wallet_address, True)
    if member.status == "SELECTED":
        session.execute(text("""
            UPDATE auto_selection_members
            SET status = 'WINDING_DOWN', winding_down_at = :now,
                retire_reason = :reason
            WHERE member_id = :id
        """), {"now": now, "reason": reason, "id": member.member_id})
        _audit_member(session, AUTO_SELECTION_TRADER_WINDING_DOWN,
                      member.wallet_address, reason=reason)
    if _has_open_shadow_position(session, owner_id, member.wallet_address):
        return "winding_down"
    _retire(session, owner_id, member, reason, now)
    return "retired"


def _reactivate(session, owner_id: str, member) -> None:
    _set_pause(session, owner_id, member.trader_candidate_id,
               member.wallet_address, False)
    session.execute(text("""
        UPDATE auto_selection_members
        SET status = 'SELECTED', winding_down_at = NULL, retire_reason = NULL
        WHERE member_id = :id
    """), {"id": member.member_id})
    _audit_member(session, AUTO_SELECTION_TRADER_SELECTED, member.wallet_address,
                  reactivated=True)


def _add(session, owner_id: str, row, now: datetime) -> None:
    followed = session.execute(text("""
        SELECT EXISTS (SELECT 1 FROM trader_follows
                       WHERE owner_id = :follow_owner AND status = 'FOLLOWED'
                         AND trader_candidate_id = :candidate)
    """), {"follow_owner": PRIMARY_OWNER_ID,
           "candidate": row.trader_candidate_id}).scalar_one()
    origin = "OWNER_FOLLOW" if followed else "AUTO"
    if not followed:
        follow_trader(session, row.wallet_address)
    grant_monitoring_consent(session, owner_id=owner_id, wallet=row.wallet_address)
    request_monitoring(session, owner_id=owner_id, wallet=row.wallet_address)
    entry = get_entry(session, owner_id, row.trader_candidate_id)
    if entry is not None and entry.status == "REQUESTED":
        transition_monitoring(session, owner_id=owner_id, wallet=row.wallet_address,
                              new_status="SUBSCRIBING")
    _set_pause(session, owner_id, row.trader_candidate_id, row.wallet_address,
               False)
    session.execute(text("""
        INSERT INTO auto_selection_members
            (owner_id, trader_candidate_id, wallet_address, origin, status,
             evaluation_id, selected_at)
        VALUES (:owner, :candidate, :wallet, :origin, 'SELECTED', :evaluation,
                :now)
    """), {"owner": owner_id, "candidate": row.trader_candidate_id,
           "wallet": row.wallet_address, "origin": origin,
           "evaluation": row.evaluation_id, "now": now})
    _audit_member(session, AUTO_SELECTION_TRADER_SELECTED, row.wallet_address,
                  origin=origin, score=str(row.score))


def reconcile(session_factory, owner_id: str, *, now: datetime) -> list[str]:
    """Bring the owner's automatic members in line with the ranking.

    Each change runs in its own transaction; a refused change (capacity,
    wallet monitored by another owner) is logged and skipped.
    """
    actions: list[str] = []
    with session_factory.begin() as session:
        authorized = consent_granted(session, owner_id)
        members = {m.trader_candidate_id: m for m in _members(session, owner_id)}
        own_slots = sum(
            1 for e in get_owner_entries(session, owner_id)
            if e.slot_number is not None and e.trader_candidate_id not in members)
        ranking = (_ranking(session, owner_id, now=now, members=members)
                   if authorized else [])
    # Traders the owner already monitors on their own are in Shadow already.
    with session_factory.begin() as session:
        manual = {e.trader_candidate_id for e in get_owner_entries(session, owner_id)
                  if e.slot_number is not None and e.trader_candidate_id not in members}
    ranking = [r for r in ranking if r.trader_candidate_id not in manual]
    capacity = max(0, MAX_ACTIVE_WALLETS - own_slots)
    desired = {r.trader_candidate_id: r for r in ranking[:capacity]}

    for candidate_id, member in members.items():
        reason = ("authorization_revoked" if not authorized
                  else "no_longer_selected")
        try:
            with session_factory.begin() as session:
                if candidate_id in desired:
                    if member.status == "WINDING_DOWN":
                        _reactivate(session, owner_id, member)
                        actions.append(f"reactivated:{member.wallet_address[-6:]}")
                    continue
                outcome = _wind_down(session, owner_id, member, reason, now)
                actions.append(f"{outcome}:{member.wallet_address[-6:]}")
        except WatchlistError as exc:
            LOG.warning("Auto selection could not wind down: %s", type(exc).__name__)

    with session_factory.begin() as session:
        holding = len(_members(session, owner_id))
    free = max(0, capacity - holding)
    for candidate_id, row in desired.items():
        if free <= 0:
            break
        if candidate_id in members:
            continue
        try:
            with session_factory.begin() as session:
                _add(session, owner_id, row, now)
            free -= 1
            actions.append(f"selected:{row.wallet_address[-6:]}")
        except (WatchlistError, FollowLimitReachedError) as exc:
            LOG.info("Auto selection skipped a trader: %s", type(exc).__name__)
    return actions


def selection_tick(engine, session_factory, owner_id: str, *,
                   now: datetime | None = None, info=None,
                   fill_reader=None) -> TickResult:
    """One worker tick. Never evaluates or selects without the owner's consent;
    still winds members down after a revocation."""
    now = now or datetime.now(UTC)
    with engine.connect() as connection:
        authorized = consent_granted(connection, owner_id)
    result = TickResult()
    if authorized:
        result = evaluation_tick(engine, now=now, info=info, fill_reader=fill_reader)
    result.actions = reconcile(session_factory, owner_id, now=now)
    return result
