"""Execution Intent persistence (Master Sections 6-7, Prompt 3 Sections 5-6).

One append-only row per decision, with the five Master versions, the
Risk Engine hashes and an audit event in the same transaction. The only
execution mode the database accepts is SHADOW (CHECK constraint); the
TESTNET / MAINNET values exist nowhere in this package except as the
refused values documented here. Day 2 never makes an intent live-eligible.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import text

from app.decision.alerts import decision_alerts
from app.decision.order_sizing import ACCEPTED, SizedOrder
from app.decision.policy import CURRENT_POLICIES, _Policy, register_policies
from app.decision.reasons import LIVE_NOT_AUTHORIZED_DAY2, UNIT_TOO_SMALL_FOR_ASSET
from app.decision.risk_engine import BLOCK, RiskResult
from app.decision.versions import (
    MASTER_VERSION_KEYS,
    ORDER_SIZING_POLICY_VERSION,
    current_versions,
)
from app.services.audit_journal import record_audit

EXECUTION_INTENT_RECORDED = "EXECUTION_INTENT_RECORDED"

REQUIRED_FIELDS = (
    "source_event_id",
    "source_wallet",
    "capital_configuration_id",
    "asset",
    "direction",
    "normalized_event_type",
    "requested_notional",
    "base_unit",
    "fallback_maximum",
    "asset_risk_state",
    "signal_status",
    "t1_detected_at",
    "t2_decided_at",
    "source_normalization_version",
)
OPTIONAL_FIELDS = (
    "source_position_id",
    "copy_relationship_id",
    "parent_intent_id",
    "user_override_amount",
    "trader_authorization_state",
    "trader_score",
    "copyability",
    "asset_authorization_state",
    "asset_risk_categories",
    "asset_risk_coverage",
    "asset_risk_evaluated_at",
    "copy_quality",
    "entry_quality",
    "opportunity_score",
    "auto_profile",
    "source_state_version",
    "t0_source_event_at",
    "decision_detail",
)
JSON_FIELDS = frozenset(
    {
        "trader_score",
        "copyability",
        "asset_risk_categories",
        "asset_risk_coverage",
        "opportunity_score",
        "sizing",
        "decision_detail",
    }
)


@dataclass(frozen=True)
class EngineVerdict:
    """Outcome of the full decision pipeline for one decision.

    ``reject_code`` is the stored code, or None to accept. A verdict can turn
    a Risk Engine pass into a rejection, never a block into an acceptance.
    """

    policy: _Policy
    reject_code: str | None
    live_ineligible_reasons: tuple[str, ...] = ()


def decide_outcome(
    risk: RiskResult, sized: SizedOrder | None
) -> tuple[str, str | None]:
    """ACCEPTED only when the Risk Engine passes and sizing (if any) accepts."""
    if risk.result == BLOCK:
        if UNIT_TOO_SMALL_FOR_ASSET in risk.reasons:  # T10: the decisive reason
            return "REJECTED", UNIT_TOO_SMALL_FOR_ASSET
        return "REJECTED", risk.reasons[0] if risk.reasons else BLOCK
    if sized is not None and sized.status != ACCEPTED:
        return "REJECTED", sized.status
    return "ACCEPTED", None


def find_primary_decision(
    connection, source_event_id: UUID, normalized_event_type: str
) -> UUID | None:
    """The decision already recorded for this source event and type, if any."""
    return connection.execute(
        text("""
            SELECT execution_intent_id FROM execution_intents
            WHERE source_event_id = :event AND normalized_event_type = :type
              AND parent_intent_id IS NULL
        """),
        {"event": source_event_id, "type": normalized_event_type},
    ).scalar_one_or_none()


def persist_decision_once(
    connection,
    fields: dict[str, Any],
    risk: RiskResult,
    sized: SizedOrder | None = None,
    verdict: EngineVerdict | None = None,
) -> tuple[UUID, bool]:
    """Restart-safe ``persist_intent`` for primary decisions.

    Returns (intent id, created). A repeated event returns the decision made
    the first time and writes nothing, even if inputs or capital changed since
    (history is never re-decided). Concurrent callers are serialized per event;
    the unique index from migration 0025 is the database backstop.
    """
    if fields.get("parent_intent_id") is not None:
        raise ValueError("A primary decision has no parent intent")
    event_id = fields.get("source_event_id")
    connection.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"fomocopy_shadow_decision_v1:{event_id}"},
    )
    existing = find_primary_decision(
        connection, event_id, fields.get("normalized_event_type")
    )
    if existing is not None:
        return existing, False
    return persist_intent(connection, fields, risk, sized, verdict), True


def persist_intent(
    connection,
    fields: dict[str, Any],
    risk: RiskResult,
    sized: SizedOrder | None = None,
    verdict: EngineVerdict | None = None,
) -> UUID:
    """Insert one execution intent and its audit event; returns its id."""
    missing = [name for name in REQUIRED_FIELDS if fields.get(name) is None]
    if missing:
        raise ValueError(f"Missing execution intent fields: {missing}")
    unknown = set(fields) - set(REQUIRED_FIELDS) - set(OPTIONAL_FIELDS)
    if unknown:
        raise ValueError(f"Unknown execution intent fields: {sorted(unknown)}")

    versions = current_versions(fields["source_normalization_version"])
    outcome, reason = decide_outcome(risk, sized)
    policies, live_reasons = CURRENT_POLICIES, [LIVE_NOT_AUTHORIZED_DAY2]
    if verdict is not None:
        if verdict.reject_code is None and outcome != "ACCEPTED":
            raise ValueError("A blocked decision cannot be accepted")
        outcome = "REJECTED" if verdict.reject_code else "ACCEPTED"
        reason = verdict.reject_code
        policies += (verdict.policy,)
        versions["decision_engine_version"] = verdict.policy.version
        live_reasons += verdict.live_ineligible_reasons
    register_policies(connection, policies)  # fail closed on any policy mismatch
    row = {name: fields.get(name) for name in REQUIRED_FIELDS + OPTIONAL_FIELDS}
    row.update(versions)
    row.update(
        {
            "order_sizing_policy_version": ORDER_SIZING_POLICY_VERSION,
            "risk_result": risk.result,
            "risk_reasons": list(risk.reasons),
            "maximum_allowed_notional": risk.max_notional,
            "calculated_notional": risk.calculated_notional,
            "min_executable_notional": risk.min_executable_notional,
            "input_hash": risk.input_hash,
            "output_hash": risk.output_hash,
            "decision_outcome": outcome,
            "reject_reason_code": reason,
            "live_eligible": False,
            "live_ineligible_reasons": live_reasons,
            "sizing": sized.record() if sized is not None else None,
        }
    )
    if risk.risk_policy_version != versions["risk_policy_version"]:
        raise ValueError("Risk result was produced by a different risk policy version")
    columns = sorted(row)
    values = ", ".join(
        f"CAST(:{c} AS jsonb)" if c in JSON_FIELDS else f":{c}" for c in columns
    )
    params = {
        c: (
            json.dumps(row[c], default=str)
            if c in JSON_FIELDS and row[c] is not None
            else row[c]
        )
        for c in columns
    }
    intent_id = connection.execute(
        text(
            f"INSERT INTO execution_intents ({', '.join(columns)}) VALUES ({values}) "
            "RETURNING execution_intent_id"
        ),
        params,
    ).scalar_one()
    record_audit(
        connection,
        action=EXECUTION_INTENT_RECORDED,
        target=f"execution_intent:{intent_id}",
        after={
            "execution_intent_id": str(intent_id),
            "decision_outcome": outcome,
            "reject_reason_code": reason,
            "execution_mode": "SHADOW",
            **{k: versions[k] for k in MASTER_VERSION_KEYS},
            "input_hash": risk.input_hash,
            "output_hash": risk.output_hash,
        },
    )
    owner_id = connection.execute(
        text("SELECT owner_id FROM capital_configurations WHERE id = :c"),
        {"c": fields["capital_configuration_id"]},
    ).scalar_one()
    decision_alerts(connection, owner_id, intent_id, outcome=outcome, reason=reason,
                    asset=fields["asset"])
    return intent_id
