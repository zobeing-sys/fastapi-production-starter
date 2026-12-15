"""
FomoCopy V1 - Per-asset Asset Risk gate (read-only, evidence only).

Separate from Global Health. Global Health answers "is the Asset Risk
service available and fresh, and are there critical incidents"; this gate
answers "may this action on THIS asset proceed, as far as asset risk is
concerned". A healthy service never implies that any asset is safe.

Inputs (Prompt 3 §18): authorization state, risk state, certification and
its expiry, policy version, critical coverage, current evidence snapshot,
hard blockers and unresolved risk events. RISK_UNKNOWN is never treated as
RISK_NORMAL.

Behaviour (Master §23/§24):
- NEW_OPEN_LIVE / INCREASE / AUTO_FALLBACK: only LIVE_AUTHORIZED +
  RISK_NORMAL with a current reviewed certification, fresh passing critical
  evidence and no unresolved warning. Anything else is BLOCKED.
- SHADOW_OBSERVE: allowed in every risk state (no real-money effect).
- SHADOW_NEW_OPEN: a new simulated position. RISK_UNKNOWN / RISK_HIGH /
  RISK_BLOCKED, unregistered assets, hard blockers and assets whose
  authorization was explicitly revoked are BLOCKED.
  RISK_NORMAL needs a current signed certification and fresh passing critical
  evidence. RISK_CAUTION passes only inside the CAUTION limits (Shadow API
  contract, "Asset risk"), checked against the caller's
  ShadowCautionContext; a missing or invalid context is BLOCKED. A passing
  gate is necessary, not sufficient: the Risk Engine still decides.
- REDUCE / FULL_CLOSE / RECOVERY_CLOSE / RECONCILIATION: never blocked by
  asset risk; asset blocks must not trap existing exposure.

The decision is evidence only. Execution stays DISABLED.

NO TRADING. NO SIGNING. NO ORDERS.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import text

from app.decision.entry_quality import GOOD
from app.services.asset_risk_certification import (
    UNRESOLVED_REVIEW_STATES,
    critical_evidence_status,
    current_certification,
)
from app.services.asset_risk_policy import (
    CERTIFIED_COVERAGE_STATUSES,
    CRITICAL_CHECKS,
    FAIL_SOFT,
    MAINNET,
    RISK_POLICY_VERSION,
    SHADOW,
    AssetRiskPolicy,
    load_policy,
    policy_approved_for,
)

RISK_INCREASING = ("NEW_OPEN_LIVE", "INCREASE", "AUTO_FALLBACK")
RISK_REDUCING = ("REDUCE", "FULL_CLOSE", "RECOVERY_CLOSE", "RECONCILIATION")
OBSERVATION = ("SHADOW_OBSERVE",)
SHADOW_NEW_OPEN = "SHADOW_NEW_OPEN"
SHADOW_NEW_RISK = (SHADOW_NEW_OPEN,)
# An explicit revocation also stops new simulated positions (product owner,
# 2026-12-15). Every other authorization state may be simulated.
REVOKED_AUTHORIZATION = "LIVE_AUTHORIZATION_REVOKED"
ACTIONS = RISK_INCREASING + RISK_REDUCING + OBSERVATION + SHADOW_NEW_RISK
HARD_BLOCK_STATES = ("RISK_HIGH", "RISK_BLOCKED")

# Decisions for SHADOW_NEW_OPEN. Neither one ever permits a live action.
ALLOWED_SHADOW_ONLY = "ALLOWED_SHADOW_ONLY"
ALLOWED_SHADOW_WITH_CAUTION_LIMITS = "ALLOWED_SHADOW_WITH_CAUTION_LIMITS"

# CAUTION controls from docs/architecture/shadow-api-contract-v1.md.
CAUTION_MAX_BASE_UNITS = 1
CAUTION_MAX_POSITIONS = 1
CAUTION_LIMITS = {
    "max_base_units": CAUTION_MAX_BASE_UNITS,
    "max_caution_positions": CAUTION_MAX_POSITIONS,
    "increase_allowed": False,
    "required_entry_quality": GOOD,
    "label": "ASSET RISK CAUTION",
    "separate_statistics": True,
    "live_eligible": False,
}


@dataclass(frozen=True)
class ShadowCautionContext:
    """Facts the caller must supply to open on a RISK_CAUTION asset.

    ``caution_positions`` counts the user's other RISK_CAUTION Shadow
    positions, open and pending. Invalid values never pass a limit.
    """

    requested_notional: Decimal
    base_unit: Decimal
    caution_positions: int
    entry_quality: str


def _positive(value) -> bool:
    return isinstance(value, Decimal) and value.is_finite() and value > 0


def caution_limit_reasons(context: ShadowCautionContext | None) -> list[str]:
    """Every CAUTION limit the request breaks. Pure; fails closed."""
    if context is None:
        return ["caution_limit:context_required"]
    reasons: list[str] = []
    if not _positive(context.base_unit) or not _positive(context.requested_notional):
        reasons.append("caution_limit:amount_invalid")
    elif context.requested_notional > CAUTION_MAX_BASE_UNITS * context.base_unit:
        reasons.append("caution_limit:max_one_base_unit")
    count = context.caution_positions
    if not isinstance(count, int) or isinstance(count, bool) or count < 0:
        reasons.append("caution_limit:position_count_invalid")
    elif count >= CAUTION_MAX_POSITIONS:
        reasons.append("caution_limit:max_one_caution_position")
    if context.entry_quality != GOOD:
        reasons.append("caution_limit:entry_quality_not_good")
    return reasons


def _caution_evidence_problems(missing: list[str]) -> list[str]:
    """Critical evidence problems that still block a RISK_CAUTION asset.

    A soft check failure is what RISK_CAUTION means, so it and the FAILED
    coverage it causes are expected. Everything else (no snapshot, expired,
    untrusted, unavailable, hard failure) still blocks.
    """
    expected: set[str] = set()
    for check in CRITICAL_CHECKS:
        soft = f"check:{check.name}:{FAIL_SOFT}"
        if soft in missing:
            expected |= {soft, f"coverage:{check.category}:FAILED"}
    return [m for m in missing if m not in expected]


def _hard_flag_categories() -> frozenset:
    from app.services.asset_risk_service import BLOCKING, HARD_FLAG_MIN_HIGH

    return frozenset(BLOCKING | HARD_FLAG_MIN_HIGH)


def _aware(value):
    if value is None:
        return None
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def evaluate_asset_risk_gate(
    connection,
    *,
    asset_id=None,
    market_identifier: str | None = None,
    action: str,
    now: datetime | None = None,
    policy: AssetRiskPolicy | None = None,
    caution: ShadowCautionContext | None = None,
) -> dict:
    """Gate one action on one asset. ``caution`` only affects SHADOW_NEW_OPEN."""
    if action not in ACTIONS:
        raise ValueError(f"Unknown action: {action}")
    now = (now or datetime.now(UTC)).astimezone(UTC)
    policy = policy or load_policy()
    if asset_id is not None:
        where, params = "id = :key", {"key": asset_id}
    elif market_identifier:
        where, params = "market_identifier = :key", {"key": market_identifier}
    else:
        raise ValueError("asset_id or market_identifier required")
    asset = connection.execute(text(f"""
        SELECT id, asset_symbol, market_identifier, authorization_state,
               risk_state, risk_coverage, risk_recheck_at, risk_policy_version,
               risk_categories
        FROM asset_registry WHERE {where}
    """), params).mappings().first()

    base = {"action": action, "execution": "DISABLED",
            "policy_version": RISK_POLICY_VERSION,
            "evaluated_at": now.isoformat(), "fully_screened": False}
    if action in RISK_REDUCING:
        return {**base, "decision": "ALLOWED", "reasons": [],
                "basis": "exit_safety_never_blocked_by_asset_risk",
                "asset_registered": asset is not None,
                "risk_state": asset["risk_state"] if asset else None}
    if asset is None:
        decision = "ALLOWED" if action in OBSERVATION else "BLOCKED"
        return {**base, "decision": decision, "reasons": ["asset_not_registered"],
                "risk_state": None}

    risk_state = asset["risk_state"] or "RISK_UNKNOWN"
    HARD_FLAG_CATEGORIES = _hard_flag_categories()  # noqa: N806
    evidence = critical_evidence_status(connection, asset["id"], now, policy)
    unresolved = connection.execute(text("""
        SELECT risk_category, severity, review_status, observed_at
        FROM asset_risk_events
        WHERE asset_registry_id = :asset
          AND (severity <> 'INFO' OR risk_category = ANY(:hard))
          AND review_status = ANY(:states)
        ORDER BY observed_at
    """), {"asset": asset["id"], "hard": sorted(_hard_flag_categories()),
           "states": list(UNRESOLVED_REVIEW_STATES)}).mappings().all()
    # Master §22 hard flags: any unresolved HIGH/CRITICAL event, or any
    # non-INFO event in a hard-flag category, whatever the scores say.
    hard_blockers = sorted({
        r["risk_category"] for r in unresolved
        if r["severity"] in ("HIGH", "CRITICAL")
        or r["risk_category"] in HARD_FLAG_CATEGORIES
    })
    coverage = asset["risk_coverage"]
    coverage = coverage if isinstance(coverage, dict) else {}
    certification_status = coverage.get("status")
    recheck = _aware(asset["risk_recheck_at"])
    certification = current_certification(connection, dict(asset), now)

    detail = {
        "asset_id": str(asset["id"]),
        "asset_symbol": asset["asset_symbol"],
        "market_identifier": asset["market_identifier"],
        "authorization_state": asset["authorization_state"],
        "risk_state": risk_state,
        "risk_categories": asset["risk_categories"] or [],
        "certification_status": certification_status,
        "certification_expires_at": recheck.isoformat() if recheck else None,
        "certification_policy_version": coverage.get("policy_version"),
        "certification_valid": certification["valid"],
        "certification_problems": certification["problems"],
        "certification_record": certification["record"],
        "policy_mainnet_approved": policy_approved_for(MAINNET, RISK_POLICY_VERSION),
        "hard_blockers": hard_blockers,
        "unresolved_events": len(unresolved),
        "critical_evidence_sufficient": evidence["sufficient"],
        "critical_evidence_missing": evidence["missing"],
        "coverage_level": evidence["coverage_level"],
        "coverage": evidence["coverage"],
        "flags": evidence["flags"],
        "evidence_snapshot": evidence["snapshot"],
    }

    if action in OBSERVATION:
        return {**base, **detail, "decision": "ALLOWED", "reasons": [],
                "basis": "shadow_observation_no_real_money_effect"}

    if action in SHADOW_NEW_RISK:
        return {**base, **detail, **_shadow_new_open(
            risk_state=risk_state, hard_blockers=hard_blockers,
            authorization_state=asset["authorization_state"],
            unresolved=bool(unresolved), certification=certification,
            evidence_missing=evidence["missing"], caution=caution)}

    reasons: list[str] = []
    if risk_state in HARD_BLOCK_STATES:
        reasons.append(f"risk_state:{risk_state}")
    elif risk_state == "RISK_CAUTION":
        reasons.append("risk_state:RISK_CAUTION:manual_review_required")
    elif risk_state == "RISK_UNKNOWN":
        reasons.append("risk_state:RISK_UNKNOWN")
    elif risk_state != "RISK_NORMAL":
        reasons.append(f"risk_state:{risk_state}")
    reasons.extend(f"hard_blocker:{c}" for c in hard_blockers)
    if unresolved and not hard_blockers:
        reasons.append("unresolved_risk_warnings")
    if risk_state == "RISK_NORMAL":
        if certification_status not in CERTIFIED_COVERAGE_STATUSES:
            reasons.append("certification:missing_or_legacy")
        else:
            reasons.extend(certification["problems"])
        if recheck is None or recheck <= now:
            reasons.append("certification:expired")
    reasons.extend(f"critical_evidence:{m}" for m in evidence["missing"])
    # Mainnet approval of the policy is FALSE by default (code change only),
    # and a live action needs a certification signed for MAINNET scope.
    if not policy_approved_for(MAINNET, RISK_POLICY_VERSION):
        reasons.append("policy_not_approved_for_mainnet")
    record = certification.get("record") or {}
    if risk_state == "RISK_NORMAL" and record.get("approval_scope") != MAINNET:
        reasons.append(f"certification_scope:{record.get('approval_scope')}")
    if asset["authorization_state"] != "LIVE_AUTHORIZED":
        reasons.append(f"authorization:{asset['authorization_state']}")
    decision = "BLOCKED" if reasons else "ALLOWED_EVIDENCE_ONLY"
    return {**base, **detail, "decision": decision, "reasons": reasons}


def _shadow_new_open(*, risk_state, authorization_state, hard_blockers,
                     unresolved, certification, evidence_missing, caution) -> dict:
    """SHADOW_NEW_OPEN decision. No live authorization is required (Prompt 3
    §68: SHADOW_ONLY assets may be simulated), but a revoked one blocks."""
    is_caution = risk_state == "RISK_CAUTION"
    reasons: list[str] = []
    if risk_state not in ("RISK_NORMAL", "RISK_CAUTION"):
        reasons.append(f"risk_state:{risk_state}")
    if authorization_state == REVOKED_AUTHORIZATION:
        reasons.append(f"authorization:{authorization_state}")
    reasons.extend(f"hard_blocker:{c}" for c in hard_blockers)
    if risk_state == "RISK_NORMAL":
        if unresolved and not hard_blockers:
            reasons.append("unresolved_risk_warnings")
        reasons.extend(certification["problems"])
    if is_caution:
        evidence_missing = _caution_evidence_problems(evidence_missing)
        reasons.extend(caution_limit_reasons(caution))
    reasons.extend(f"critical_evidence:{m}" for m in evidence_missing)
    if not policy_approved_for(SHADOW, RISK_POLICY_VERSION):
        reasons.append("policy_not_approved_for_shadow")
    if reasons:
        decision = "BLOCKED"
    elif is_caution:
        decision = ALLOWED_SHADOW_WITH_CAUTION_LIMITS
    else:
        decision = ALLOWED_SHADOW_ONLY
    return {
        "decision": decision, "reasons": reasons,
        "basis": "shadow_new_position_simulation_only",
        "live_eligible": False,
        "caution_limits": dict(CAUTION_LIMITS) if is_caution else None,
    }


def gate_summary(connection, *, now: datetime | None = None,
                 policy: AssetRiskPolicy | None = None, limit: int = 200) -> dict:
    """Per-asset NEW_OPEN_LIVE gate decisions for observed/registered assets."""
    from app.services.critical_evidence import MARKET_IDENTIFIER_PREFIX

    ids = connection.execute(text("""
        SELECT id FROM asset_registry WHERE market_identifier LIKE :prefix
        ORDER BY market_identifier LIMIT :limit
    """), {"prefix": MARKET_IDENTIFIER_PREFIX + "%", "limit": limit}).scalars().all()
    decisions = [
        evaluate_asset_risk_gate(connection, asset_id=i, action="NEW_OPEN_LIVE",
                                 now=now, policy=policy)
        for i in ids
    ]
    return {
        "assets": len(decisions),
        "new_open_allowed_evidence_only": sum(
            d["decision"] == "ALLOWED_EVIDENCE_ONLY" for d in decisions),
        "new_open_blocked": sum(d["decision"] == "BLOCKED" for d in decisions),
        "execution": "DISABLED",
    }
