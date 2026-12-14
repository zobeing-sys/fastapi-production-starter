"""Versions recorded on every decision (Master Section 6).

Versions are code constants. A behaviour change requires a new version
string and a new ``policy_versions`` row; values never come from the
environment.
"""

from __future__ import annotations

from app.services.asset_risk_policy import (
    RISK_POLICY_VERSION as ASSET_RISK_POLICY_VERSION,
)

DECISION_ENGINE_VERSION = "decision-engine-v1.0.0"
CAPITAL_POLICY_VERSION = "capital-v1.0.0"
RISK_POLICY_VERSION = "risk-v1.0.0"
ORDER_SIZING_POLICY_VERSION = "order-sizing-v1.0.0"

MASTER_VERSION_KEYS = (
    "decision_engine_version",
    "risk_policy_version",
    "asset_risk_policy_version",
    "capital_policy_version",
    "source_normalization_version",
)


def current_versions(source_normalization_version: str) -> dict[str, str]:
    """The five Master Section 6 versions for one decision."""
    if not source_normalization_version:
        raise ValueError("source_normalization_version is required")
    return {
        "decision_engine_version": DECISION_ENGINE_VERSION,
        "risk_policy_version": RISK_POLICY_VERSION,
        "asset_risk_policy_version": ASSET_RISK_POLICY_VERSION,
        "capital_policy_version": CAPITAL_POLICY_VERSION,
        "source_normalization_version": source_normalization_version,
    }
