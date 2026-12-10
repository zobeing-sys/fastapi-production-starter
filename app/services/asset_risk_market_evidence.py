"""
FomoCopy V1 - Read-only Asset Risk evidence producer (Hyperliquid market data).

For each registered Hyperliquid perp asset (bounded per run, oldest evidence
first) this producer:

1. reads metaAndAssetCtxs once per run and l2Book once per asset through
   post_info_request, i.e. through the shared, durable, weighted Hyperliquid
   limiter under work class ASSET_RISK_REFRESH (P2). A denied or failed
   request is never retried here and never replaced by invented data;
2. evaluates the critical checks of asset_risk_policy (pure functions);
3. persists one evidence snapshot (policy version, source, source time,
   collection time, expiry, every check with its measured inputs);
4. records per-category coverage (VERIFIED with expiry / FAILED /
   NOT_AVAILABLE), audited;
5. escalates risk through record_risk_warning when a check fails (escalate
   only, deduplicated against unresolved events);
6. lapses an expired RISK_NORMAL certification to RISK_UNKNOWN (audited).

It never promotes risk, never certifies RISK_NORMAL, and never reads or
writes authorization_state.

NO TRADING. NO SIGNING. NO ORDERS.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import text

from app.models.asset_registry import AssetRegistry
from app.models.asset_risk_event import AssetRiskEvent
from app.services.asset_risk_coverage import audit_asset_event, record_category_coverage
from app.services.asset_risk_policy import (
    CHECKS_BY_NAME,
    CRITICAL_CHECKS,
    CRITICAL_COVERAGE_CATEGORIES,
    EVIDENCE_SOURCE,
    FAIL_HARD,
    FAIL_SOFT,
    PASS,
    RISK_COVERAGE_INCOMPLETE,
    RISK_POLICY_VERSION,
    UNAVAILABLE,
    AssetRiskPolicy,
    load_policy,
)
from app.services.critical_evidence import MARKET_IDENTIFIER_PREFIX, utc_now
from app.services.rate_limit_priority import ASSET_RISK_REFRESH, request_priority

LOG = logging.getLogger("fomocopy.asset_risk_market_evidence")
ACTOR = "asset-risk-market-evidence"
# Producer identity recorded on every snapshot. Certification only accepts
# snapshots carrying this producer and source, a content hash that matches,
# and raw provider inputs from which every check is recomputed.
COLLECTOR_ID = "asset-risk-market-evidence/v1"
CERTIFICATION_EXPIRED = "CERTIFICATION_EXPIRED"
SEVERITY_RANK = {"INFO": 0, "WARNING": 1, "HIGH": 2, "CRITICAL": 3}
BPS = Decimal(10000)
INVALID_PRICE = "invalid_mark_or_oracle"


# ---------------------------------------------------------------------------
# Parsing (strict; anything unexpected is unusable evidence)
# ---------------------------------------------------------------------------


def _decimal(value: Any) -> Decimal | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return number if number.is_finite() else None


def parse_meta_and_asset_ctxs(payload: Any) -> dict[str, list[dict]]:
    """Index metaAndAssetCtxs by exact universe name.

    Returns name -> list of {"meta": universe entry, "ctx": asset context}
    (a list so that duplicate names are detected, never collapsed).
    """
    if not isinstance(payload, list) or len(payload) != 2:
        raise ValueError("metaAndAssetCtxs must be a 2-element list")
    meta, ctxs = payload
    if not isinstance(meta, dict) or not isinstance(meta.get("universe"), list):
        raise ValueError("metaAndAssetCtxs meta.universe missing")
    if not isinstance(ctxs, list) or len(ctxs) != len(meta["universe"]):
        raise ValueError("metaAndAssetCtxs contexts do not align with universe")
    index: dict[str, list[dict]] = {}
    for entry, ctx in zip(meta["universe"], ctxs, strict=True):
        if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
            raise ValueError("Invalid universe entry")
        if not isinstance(ctx, dict):
            raise ValueError("Invalid asset context")
        index.setdefault(entry["name"], []).append({"meta": entry, "ctx": ctx})
    return index


def _levels(side: Any, *, descending: bool) -> list[tuple[Decimal, Decimal]]:
    if not isinstance(side, list):
        raise ValueError("Invalid book side")
    levels: list[tuple[Decimal, Decimal]] = []
    for level in side:
        if not isinstance(level, dict):
            raise ValueError("Invalid book level")
        px, sz = _decimal(level.get("px")), _decimal(level.get("sz"))
        if px is None or sz is None or px <= 0 or sz <= 0:
            raise ValueError("Invalid book level price or size")
        levels.append((px, sz))
    for (a, _), (b, _) in zip(levels, levels[1:], strict=False):
        if (descending and not a > b) or (not descending and not a < b):
            raise ValueError("Book side is not strictly ordered")
    return levels


def parse_l2_book(payload: Any, coin: str) -> dict:
    """Validate an l2Book response: bids descending, asks ascending,
    not crossed, matching coin, integer millisecond time."""
    if not isinstance(payload, dict):
        raise ValueError("l2Book must be an object")
    if payload.get("coin") != coin:
        raise ValueError("l2Book coin mismatch")
    time_ms = payload.get("time")
    if isinstance(time_ms, bool) or not isinstance(time_ms, int) or time_ms <= 0:
        raise ValueError("l2Book time missing")
    levels = payload.get("levels")
    if not isinstance(levels, list) or len(levels) != 2:
        raise ValueError("l2Book levels must have two sides")
    bids = _levels(levels[0], descending=True)
    asks = _levels(levels[1], descending=False)
    if bids and asks and not bids[0][0] < asks[0][0]:
        raise ValueError("l2Book is crossed")
    return {"bids": bids, "asks": asks, "time": datetime.fromtimestamp(
        time_ms / 1000, tz=UTC)}


# ---------------------------------------------------------------------------
# Pure check evaluation
# ---------------------------------------------------------------------------


def _result(outcome: str, **detail) -> dict:
    return {"outcome": outcome, **{k: (str(v) if isinstance(v, Decimal) else v)
                                   for k, v in detail.items()}}


def _bps(a: Decimal, b: Decimal) -> Decimal:
    return (abs(a - b) / b * BPS).quantize(Decimal("0.01"))


def _walk(levels, notional: Decimal) -> Decimal | None:
    """Average fill price for `notional` from visible levels; None if the
    visible book cannot fill it."""
    remaining, cost, size = notional, Decimal(0), Decimal(0)
    for px, sz in levels:
        level_notional = px * sz
        take = min(level_notional, remaining)
        cost += take
        size += take / px
        remaining -= take
        if remaining <= 0:
            return cost / size
    return None


def evaluate_market_checks(
    market_name: str,
    meta_index: dict[str, list[dict]] | None,
    book: dict | None,
    policy: AssetRiskPolicy,
    *,
    meta_error: str | None = None,
    book_error: str | None = None,
) -> dict[str, dict]:
    """Evaluate every critical check. Missing inputs give UNAVAILABLE."""
    checks = {c.name: _result(UNAVAILABLE, reason="not_evaluated")
              for c in CRITICAL_CHECKS}
    if meta_index is None:
        reason = f"meta_unavailable:{meta_error or 'unknown'}"
        return {name: _result(UNAVAILABLE, reason=reason) for name in checks}

    matches = meta_index.get(market_name, [])
    if len(matches) != 1:
        checks["ASSET_IDENTITY"] = _result(
            FAIL_HARD, reason="not_listed" if not matches else "ambiguous",
            market=market_name, matches=len(matches),
            case_insensitive_matches=sorted(
                n for n in meta_index if n.lower() == market_name.lower()
            )[:5],
        )
        return checks
    entry, ctx = matches[0]["meta"], matches[0]["ctx"]
    checks["ASSET_IDENTITY"] = _result(
        PASS, market=market_name, sz_decimals=entry.get("szDecimals"),
    )

    delisted = entry.get("isDelisted", False)
    if not isinstance(delisted, bool):
        checks["MARKET_SUSPENSION"] = _result(UNAVAILABLE, reason="invalid_isDelisted")
    elif delisted:
        checks["MARKET_SUSPENSION"] = _result(FAIL_HARD, reason="isDelisted")
    else:
        checks["MARKET_SUSPENSION"] = _result(PASS, is_delisted=False)

    mark, oracle = _decimal(ctx.get("markPx")), _decimal(ctx.get("oraclePx"))
    ctx_mid = _decimal(ctx.get("midPx"))
    volume = _decimal(ctx.get("dayNtlVlm"))
    book_ok = book is not None
    bids = book["bids"] if book_ok else []
    asks = book["asks"] if book_ok else []
    book_unavailable = f"book_unavailable:{book_error or 'unknown'}"

    if mark is None or oracle is None or mark <= 0 or oracle <= 0:
        checks["MARKET_AVAILABILITY"] = _result(UNAVAILABLE, reason=INVALID_PRICE)
    elif not book_ok:
        checks["MARKET_AVAILABILITY"] = _result(UNAVAILABLE, reason=book_unavailable)
    elif not bids or not asks:
        checks["MARKET_AVAILABILITY"] = _result(
            FAIL_HARD, reason="empty_book_side", bid_levels=len(bids),
            ask_levels=len(asks))
    else:
        checks["MARKET_AVAILABILITY"] = _result(
            PASS, mark_px=mark, oracle_px=oracle, bid_levels=len(bids),
            ask_levels=len(asks))

    if volume is None or volume < 0:
        checks["LIQUIDITY"] = _result(UNAVAILABLE, reason="invalid_dayNtlVlm")
    elif volume == 0:
        checks["LIQUIDITY"] = _result(FAIL_HARD, day_ntl_vlm=volume,
                                      minimum=policy.min_day_notional_volume_usd)
    elif volume < policy.min_day_notional_volume_usd:
        checks["LIQUIDITY"] = _result(FAIL_SOFT, day_ntl_vlm=volume,
                                      minimum=policy.min_day_notional_volume_usd)
    else:
        checks["LIQUIDITY"] = _result(PASS, day_ntl_vlm=volume,
                                      minimum=policy.min_day_notional_volume_usd)

    two_sided = book_ok and bids and asks
    book_mid = (bids[0][0] + asks[0][0]) / 2 if two_sided else None

    if mark is None or oracle is None or mark <= 0 or oracle <= 0:
        checks["PRICE_INTEGRITY"] = _result(UNAVAILABLE, reason=INVALID_PRICE)
    else:
        divergences = {"mark_vs_oracle_bps": _bps(mark, oracle)}
        if ctx_mid is not None and ctx_mid > 0:
            divergences["mid_vs_oracle_bps"] = _bps(ctx_mid, oracle)
        if book_mid is not None:
            divergences["book_mid_vs_oracle_bps"] = _bps(book_mid, oracle)
        worst = max(divergences.values())
        detail = {k: str(v) for k, v in divergences.items()}
        if worst > policy.price_divergence_hard_bps:
            checks["PRICE_INTEGRITY"] = _result(
                FAIL_HARD, worst_bps=worst, hard_bps=policy.price_divergence_hard_bps,
                **detail)
        elif worst > policy.price_divergence_soft_bps:
            checks["PRICE_INTEGRITY"] = _result(
                FAIL_SOFT, worst_bps=worst, soft_bps=policy.price_divergence_soft_bps,
                **detail)
        elif book_mid is None:
            checks["PRICE_INTEGRITY"] = _result(
                UNAVAILABLE, reason=book_unavailable if not book_ok else "no_book_mid",
                **detail)
        else:
            checks["PRICE_INTEGRITY"] = _result(PASS, worst_bps=worst, **detail)

    if not book_ok:
        for name in ("ORDER_BOOK_DEPTH", "SPREAD", "EXECUTION_FEASIBILITY"):
            checks[name] = _result(UNAVAILABLE, reason=book_unavailable)
        return checks
    if not two_sided:
        for name in ("ORDER_BOOK_DEPTH", "SPREAD", "EXECUTION_FEASIBILITY"):
            checks[name] = _result(FAIL_HARD, reason="empty_book_side")
        return checks

    band = book_mid * Decimal(policy.depth_band_bps) / BPS
    bid_depth = sum((px * sz for px, sz in bids if px >= book_mid - band), Decimal(0))
    ask_depth = sum((px * sz for px, sz in asks if px <= book_mid + band), Decimal(0))
    thinner = min(bid_depth, ask_depth).quantize(Decimal("0.01"))
    checks["ORDER_BOOK_DEPTH"] = _result(
        PASS if thinner >= policy.min_depth_notional_usd else FAIL_SOFT,
        thinner_side_notional=thinner, bid_notional=bid_depth.quantize(Decimal("0.01")),
        ask_notional=ask_depth.quantize(Decimal("0.01")),
        band_bps=policy.depth_band_bps, minimum=policy.min_depth_notional_usd,
        visible_levels_only=True)

    spread = ((asks[0][0] - bids[0][0]) / book_mid * BPS).quantize(Decimal("0.01"))
    spread_outcome = (
        PASS if spread <= policy.max_spread_bps
        else FAIL_SOFT if spread <= policy.hard_spread_bps else FAIL_HARD
    )
    checks["SPREAD"] = _result(spread_outcome, spread_bps=spread,
                               max_bps=policy.max_spread_bps,
                               hard_bps=policy.hard_spread_bps)

    notional = Decimal(policy.reference_notional_usd)
    buy, sell = _walk(asks, notional), _walk(bids, notional)
    if buy is None or sell is None:
        checks["EXECUTION_FEASIBILITY"] = _result(
            FAIL_HARD, reason="visible_book_cannot_fill_reference_notional",
            reference_notional=policy.reference_notional_usd,
            buy_fillable=buy is not None, sell_fillable=sell is not None)
    else:
        slip = max((buy - book_mid) / book_mid, (book_mid - sell) / book_mid) * BPS
        slip = slip.quantize(Decimal("0.01"))
        checks["EXECUTION_FEASIBILITY"] = _result(
            PASS if slip <= policy.max_slippage_bps else FAIL_SOFT,
            estimated_slippage_bps=slip, max_bps=policy.max_slippage_bps,
            reference_notional=policy.reference_notional_usd,
            estimate="visible_l2_book_walk_no_execution")
    return checks


def evaluate_from_raw(
    market_name: str,
    meta_index: dict[str, list[dict]] | None,
    raw_book: Any,
    collected_at: datetime,
    policy: AssetRiskPolicy,
    *,
    meta_error: str | None = None,
    book_error: str | None = None,
) -> dict:
    """Parse, validate and evaluate one asset from raw provider data.

    The single evaluation path used by the collector AND by certification
    (which recomputes every check from the stored raw inputs with the
    server's own policy). Returns checks, parsed book, source time and the
    raw inputs to persist.
    """
    book = None
    if raw_book is not None:
        try:
            book = parse_l2_book(raw_book, market_name)
        except ValueError as exc:
            book_error = f"invalid_book:{exc}"[:120]
    if book is not None and abs(
        (collected_at - book["time"]).total_seconds()
    ) > policy.source_time_max_skew_seconds:
        book, book_error = None, "book_time_outside_skew"
    checks = evaluate_market_checks(market_name, meta_index, book, policy,
                                    meta_error=meta_error, book_error=book_error)
    raw_inputs = {
        "market": market_name,
        "meta_available": meta_index is not None,
        "universe_matches": (meta_index or {}).get(market_name, []),
        "case_insensitive_matches": sorted(
            n for n in (meta_index or {}) if n.lower() == market_name.lower()
        )[:5],
        "book": raw_book if isinstance(raw_book, dict) else None,
        "meta_error": meta_error,
        "book_error": book_error,
    }
    return {"checks": checks, "book": book,
            "source_time": book["time"] if book is not None else None,
            "raw_inputs": raw_inputs}


def recompute_checks_from_raw(raw_inputs: Any, collected_at: datetime,
                              policy: AssetRiskPolicy) -> dict[str, dict] | None:
    """Re-evaluate stored raw provider inputs; None if they are unusable."""
    if not isinstance(raw_inputs, dict) or not raw_inputs.get("meta_available"):
        return None
    market_name = raw_inputs.get("market")
    matches = raw_inputs.get("universe_matches")
    if not isinstance(market_name, str) or not isinstance(matches, list):
        return None
    try:
        index = parse_meta_and_asset_ctxs([
            {"universe": [m.get("meta") for m in matches]},
            [m.get("ctx") for m in matches],
        ]) if matches else {}
    except (ValueError, AttributeError):
        return None
    return evaluate_from_raw(market_name, index, raw_inputs.get("book"),
                             collected_at, policy)["checks"]


def evaluate_and_persist(session, asset: AssetRegistry, *, meta_payload: Any,
                         book_payload: Any, collected_at: datetime,
                         policy: AssetRiskPolicy) -> dict:
    """Collector path for already fetched provider payloads (one asset)."""
    market_name = asset.market_identifier[len(MARKET_IDENTIFIER_PREFIX):]
    meta_index = parse_meta_and_asset_ctxs(meta_payload)
    evaluation = evaluate_from_raw(market_name, meta_index, book_payload,
                                   collected_at, policy)
    return persist_asset_evidence(
        session, asset, checks=evaluation["checks"],
        source_time=evaluation["source_time"], collected_at=collected_at,
        policy=policy, raw_inputs=evaluation["raw_inputs"])


def aggregate_outcome(checks: dict[str, dict]) -> str:
    outcomes = {item["outcome"] for item in checks.values()}
    for outcome in (FAIL_HARD, FAIL_SOFT, UNAVAILABLE):
        if outcome in outcomes:
            return outcome
    return PASS


def category_coverage(checks: dict[str, dict]) -> dict[str, str]:
    """Per critical category: VERIFIED only when every mapped check passed."""
    result: dict[str, str] = {}
    for category in CRITICAL_COVERAGE_CATEGORIES:
        outcomes = [checks[c.name]["outcome"] for c in CRITICAL_CHECKS
                    if c.category == category]
        if any(o in (FAIL_SOFT, FAIL_HARD) for o in outcomes):
            result[category] = "FAILED"
        elif all(o == PASS for o in outcomes):
            result[category] = "VERIFIED"
        else:
            result[category] = "NOT_AVAILABLE"
    return result


# ---------------------------------------------------------------------------
# Persistence
# ---------------------------------------------------------------------------


def _lock(session, asset: AssetRegistry) -> None:
    session.flush()
    session.refresh(asset, with_for_update=True)


def _has_unresolved_at_least(session, asset_id, category: str, severity: str) -> bool:
    rows = session.execute(text("""
        SELECT severity FROM asset_risk_events
        WHERE asset_registry_id = :asset AND risk_category = :category
          AND review_status IN ('OPEN','ACKNOWLEDGED','REQUIRES_REVIEW')
    """), {"asset": asset_id, "category": category}).scalars().all()
    return any(SEVERITY_RANK.get(s, 0) >= SEVERITY_RANK[severity] for s in rows)


def _ts(value) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat(timespec="microseconds")


def snapshot_content_sha256(row: dict) -> str:
    """Deterministic SHA-256 of a snapshot's evidence content.

    Covers asset, policy version, source, producer, source/collection/expiry
    times, outcome, every check and the raw provider inputs. Recomputed from
    the stored row before any certification.
    """
    from hashlib import sha256

    content = {
        "asset_registry_id": str(row["asset_registry_id"]),
        "policy_version": row["policy_version"],
        "source": row["source"],
        "producer": row["producer"],
        "source_time": _ts(row["source_time"]),
        "collected_at": _ts(row["collected_at"]),
        "expires_at": _ts(row["expires_at"]),
        "outcome": row["outcome"],
        "checks": row["checks"],
        "raw_inputs": row["raw_inputs"],
    }
    encoded = json.dumps(content, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=True)
    return sha256(encoded.encode("utf-8")).hexdigest()


def _insert_snapshot(session, asset, *, policy, source_time, collected_at,
                     checks, outcome, raw_inputs=None) -> int:
    expires = collected_at + timedelta(seconds=policy.evidence_ttl_seconds)
    # Round-trip through JSON so the hash covers exactly what jsonb stores.
    checks = json.loads(json.dumps(checks))
    raw_inputs = json.loads(json.dumps(raw_inputs)) if raw_inputs is not None else None
    content_hash = snapshot_content_sha256({
        "asset_registry_id": asset.id, "policy_version": RISK_POLICY_VERSION,
        "source": EVIDENCE_SOURCE, "producer": COLLECTOR_ID,
        "source_time": source_time, "collected_at": collected_at,
        "expires_at": expires, "outcome": outcome, "checks": checks,
        "raw_inputs": raw_inputs,
    })
    return session.execute(text("""
        INSERT INTO asset_risk_evidence_snapshots
            (asset_registry_id, policy_version, source, producer, source_time,
             collected_at, expires_at, outcome, checks, raw_inputs,
             content_sha256)
        VALUES (:asset, :version, :source, :producer, :source_time, :collected,
                :expires, :outcome, CAST(:checks AS jsonb),
                CAST(:raw AS jsonb), :hash)
        RETURNING id
    """), {
        "asset": asset.id, "version": RISK_POLICY_VERSION,
        "source": EVIDENCE_SOURCE, "producer": COLLECTOR_ID,
        "source_time": source_time, "collected": collected_at,
        "expires": expires, "outcome": outcome, "checks": json.dumps(checks),
        "raw": json.dumps(raw_inputs) if raw_inputs is not None else None,
        "hash": content_hash,
    }).scalar_one()


def _lapse_expired_certification(session, asset, now: datetime) -> bool:
    if asset.risk_state != "RISK_NORMAL":
        return False
    recheck = asset.risk_recheck_at
    if recheck is not None and recheck.tzinfo is None:
        recheck = recheck.replace(tzinfo=UTC)
    if recheck is not None and recheck > now:
        return False
    from app.services.asset_risk_service import event_fingerprint

    fingerprint = event_fingerprint(str(asset.id), CERTIFICATION_EXPIRED, ACTOR,
                                    "", now)
    session.add(AssetRiskEvent(
        asset_registry_id=asset.id, asset=asset.asset_symbol,
        risk_category=CERTIFICATION_EXPIRED, severity="INFO", source=ACTOR,
        observed_at=now,
        evidence_summary="RISK_NORMAL certification expired; reviewed "
                         "re-certification with current evidence required.",
        previous_risk_state="RISK_NORMAL", new_risk_state="RISK_UNKNOWN",
        review_status="OPEN", event_fingerprint=fingerprint,
    ))
    session.flush()
    before = dict(asset.risk_coverage or {})
    asset.risk_state = "RISK_UNKNOWN"
    asset.risk_coverage = {
        "status": RISK_COVERAGE_INCOMPLETE, "inputs": {},
        "missing_evidence": ["reviewed_certification"],
        "previous_certification": before, "lapsed_at": now.isoformat(),
    }
    audit_asset_event(session, action="asset_risk_certification_expired",
                      asset_id=asset.id,
                      before={"risk_state": "RISK_NORMAL",
                              "risk_recheck_at": str(recheck)},
                      after={"risk_state": "RISK_UNKNOWN",
                             "authorization_state": asset.authorization_state,
                             "authorization_unchanged": True},
                      actor_id=ACTOR)
    return True


def persist_asset_evidence(
    session,
    asset: AssetRegistry,
    *,
    checks: dict[str, dict],
    source_time: datetime | None,
    collected_at: datetime,
    policy: AssetRiskPolicy,
    raw_inputs: dict | None = None,
) -> dict:
    """Write one asset's evidence, coverage and escalations (caller's txn).

    Without raw_inputs the snapshot is recorded but can never support a
    certification (provenance cannot be recomputed).
    """
    from app.services.asset_risk_service import record_risk_warning

    _lock(session, asset)
    authorization_before = asset.authorization_state
    outcome = aggregate_outcome(checks)
    snapshot_id = _insert_snapshot(session, asset, policy=policy,
                                   source_time=source_time,
                                   collected_at=collected_at, checks=checks,
                                   outcome=outcome, raw_inputs=raw_inputs)
    reference = f"asset_risk_evidence_snapshots:{snapshot_id}"
    coverage = category_coverage(checks)
    for category, status in coverage.items():
        detail = {name: checks[name] for name, c in CHECKS_BY_NAME.items()
                  if c.category == category}
        record_category_coverage(
            session, asset=asset, category=category, status=status,
            source=EVIDENCE_SOURCE,
            verified_at=collected_at if status == "VERIFIED" else None,
            max_age=timedelta(seconds=policy.evidence_ttl_seconds),
            source_reference=reference,
            detail={"policy_version": RISK_POLICY_VERSION, "checks": detail},
            actor_id=ACTOR, now=collected_at,
        )

    lapsed = _lapse_expired_certification(session, asset, collected_at)

    escalations = []
    for check in CRITICAL_CHECKS:
        result = checks[check.name]
        if result["outcome"] not in (FAIL_SOFT, FAIL_HARD):
            continue
        severity = check.hard_severity if result["outcome"] == FAIL_HARD else "WARNING"
        if _has_unresolved_at_least(session, asset.id, check.category, severity):
            continue
        summary = json.dumps({"check": check.name, **result}, sort_keys=True)[:1900]
        event = record_risk_warning(
            session, asset=asset, category=check.category, severity=severity,
            source=EVIDENCE_SOURCE, evidence_summary=summary,
            observed_at=collected_at,
            source_reference=f"{reference}:{check.name}",
        )
        escalations.append({"check": check.name, "severity": severity,
                            "new_risk_state": event.new_risk_state})

    asset.last_market_update_at = collected_at
    asset.last_risk_evaluated_at = collected_at
    market = checks["MARKET_SUSPENSION"]["outcome"]
    if checks["ASSET_IDENTITY"]["outcome"] == FAIL_HARD:
        asset.market_status = "NOT_LISTED"
    elif market == FAIL_HARD:
        asset.market_status = "DELISTED"
    elif market == PASS and checks["MARKET_AVAILABILITY"]["outcome"] == PASS:
        asset.market_status = "ACTIVE"
    session.flush()
    if asset.authorization_state != authorization_before:
        raise RuntimeError("Authorization changed during risk evidence production")
    return {"asset": asset.market_identifier, "snapshot_id": snapshot_id,
            "outcome": outcome, "coverage": coverage, "escalations": escalations,
            "certification_lapsed": lapsed, "risk_state": asset.risk_state}


def select_assets_for_refresh(
    session, limit: int, only_asset_ids=None,
) -> list[AssetRegistry]:
    scope = "AND a.id = ANY(:only)" if only_asset_ids is not None else ""
    ids = session.execute(text(f"""
        SELECT a.id
        FROM asset_registry a
        LEFT JOIN LATERAL (
            SELECT max(collected_at) AS last_collected
            FROM asset_risk_evidence_snapshots s
            WHERE s.asset_registry_id = a.id
        ) s ON true
        WHERE a.market_identifier LIKE :prefix {scope}
        ORDER BY s.last_collected NULLS FIRST, a.market_identifier
        LIMIT :limit
    """), {"prefix": MARKET_IDENTIFIER_PREFIX + "%", "limit": limit,
           "only": list(only_asset_ids or [])}).scalars().all()
    return [session.get(AssetRegistry, i) for i in ids]


def _error_name(exc: BaseException) -> str:
    reason = getattr(exc, "reason", None)
    name = type(exc).__name__
    return f"{name}:{reason}"[:120] if isinstance(reason, str) else name


def run_asset_market_evidence(
    factory,
    *,
    fetch: Callable[[dict], Any] | None = None,
    now: Callable[[], datetime] = utc_now,
    policy: AssetRiskPolicy | None = None,
    only_asset_ids=None,
) -> dict:
    """One bounded, read-only evidence pass. Returns a summary.

    only_asset_ids scopes the pass (targeted recheck, e.g. before a review).

    status AVAILABLE: market metadata was read and evidence was recorded.
    status UNAVAILABLE: market metadata could not be read (every evaluated
    asset is recorded NOT_AVAILABLE; no risk state changes).
    """
    if fetch is None:
        from app.services.hyperliquid_account_state import post_info_request

        fetch = post_info_request
    policy = policy or load_policy()

    with factory() as session:
        targets = [(a.id, a.market_identifier) for a in select_assets_for_refresh(
            session, policy.max_assets_per_run, only_asset_ids)]
    if not targets:
        return {"status": "AVAILABLE", "evaluated": 0, "results": [],
                "policy_version": RISK_POLICY_VERSION}

    meta_index, meta_error = None, None
    with request_priority(ASSET_RISK_REFRESH):
        try:
            meta_index = parse_meta_and_asset_ctxs(fetch({"type": "metaAndAssetCtxs"}))
        except Exception as exc:  # fail closed: no evidence, never invented
            meta_error = _error_name(exc)
            LOG.warning("Asset risk market metadata unavailable: %s", meta_error)

    results, book_failures = [], 0
    for asset_id, identifier in targets:
        market_name = identifier[len(MARKET_IDENTIFIER_PREFIX):]
        raw_book, book_error = None, None
        if meta_index is not None and len(meta_index.get(market_name, [])) == 1:
            with request_priority(ASSET_RISK_REFRESH):
                try:
                    raw_book = fetch({"type": "l2Book", "coin": market_name})
                except Exception as exc:
                    book_error = _error_name(exc)
        collected_at = now().astimezone(UTC)
        evaluation = evaluate_from_raw(
            market_name, meta_index, raw_book, collected_at, policy,
            meta_error=meta_error, book_error=book_error)
        if evaluation["book"] is None and meta_index is not None and (
            len(meta_index.get(market_name, [])) == 1
        ):
            book_failures += 1
        try:
            with factory.begin() as session:
                asset = session.get(AssetRegistry, asset_id)
                results.append(persist_asset_evidence(
                    session, asset, checks=evaluation["checks"],
                    source_time=evaluation["source_time"],
                    collected_at=collected_at, policy=policy,
                    raw_inputs=evaluation["raw_inputs"]))
        except Exception as exc:
            LOG.exception("Asset risk evidence could not be persisted")
            results.append({"asset": identifier, "outcome": "PERSIST_FAILED",
                            "error": type(exc).__name__})

    persisted = [r for r in results if r.get("outcome") != "PERSIST_FAILED"]
    status = (
        "AVAILABLE"
        if meta_index is not None and persisted and book_failures < len(targets)
        else "UNAVAILABLE"
    )
    return {
        "status": status,
        "policy_version": RISK_POLICY_VERSION,
        "evaluated": len(targets),
        "persisted": len(persisted),
        "meta_error": meta_error,
        "book_failures": book_failures,
        "outcomes": {o: sum(1 for r in results if r.get("outcome") == o)
                     for o in (PASS, FAIL_SOFT, FAIL_HARD, UNAVAILABLE,
                               "PERSIST_FAILED")},
        "results": results,
    }
