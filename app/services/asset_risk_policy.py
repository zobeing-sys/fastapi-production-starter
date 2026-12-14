"""
FomoCopy V1 - Asset Risk policy (versioned, reviewed configuration).

Three separate concepts, never merged:

- Asset Authorization  (asset_registry.authorization_state): may this asset
  ever be traded live. Never written by Asset Risk code.
- Asset Risk State     (asset_registry.risk_state): RISK_UNKNOWN, RISK_NORMAL,
  RISK_CAUTION, RISK_HIGH, RISK_BLOCKED.
- Risk Coverage        (asset_risk_category_coverage + risk_coverage): which
  risk categories currently carry fresh evidence, in the Master §21
  vocabulary SUPPORTED / PARTIALLY_SUPPORTED / NOT_CONFIGURED / NOT_AVAILABLE.

Critical coverage (Master §21 "critical safety evidence", 2D §8/§9):
RISK_NORMAL may only be certified, by a named reviewer, when every CRITICAL
check below has fresh, passing, source-identified evidence collected under
the current policy version. The remaining risk categories stay visible with
their actual coverage; while any of them lacks evidence the asset carries
RISK_COVERAGE_INCOMPLETE and coverage level PARTIALLY_SUPPORTED. The system
never claims an asset is fully screened.

Hard safety blockers (Master §22) override every score: they always map to
RISK_HIGH or RISK_BLOCKED and can only be cleared by a reviewed process.

Thresholds are POLICY parameters (not provider limits). Defaults are
conservative proposals that the operator must confirm; every value can be
overridden with FOMOCOPY_ASSET_RISK_<NAME>.

NO TRADING. NO SIGNING. NO ORDERS.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, fields

from app.models.asset_registry import RISK_CATEGORIES

LOG = logging.getLogger("fomocopy.asset_risk_policy")

RISK_POLICY_VERSION = "asset-risk-v1.0.0"
EVIDENCE_SOURCE = "hyperliquid-info:metaAndAssetCtxs+l2Book"

# Check outcomes.
PASS = "PASS"
FAIL_SOFT = "FAIL_SOFT"  # elevated risk: WARNING -> RISK_CAUTION
FAIL_HARD = "FAIL_HARD"  # hard safety blocker: HIGH/CRITICAL
UNAVAILABLE = "UNAVAILABLE"  # no usable evidence: no state change, no cert
OUTCOMES = (PASS, FAIL_SOFT, FAIL_HARD, UNAVAILABLE)


@dataclass(frozen=True)
class CriticalCheck:
    name: str
    category: str  # coverage category this check provides evidence for
    hard_severity: str  # severity recorded for FAIL_HARD
    description: str


# The critical checks required for a reviewed RISK_NORMAL certification.
CRITICAL_CHECKS: tuple[CriticalCheck, ...] = (
    CriticalCheck(
        "ASSET_IDENTITY", "UNVERIFIED_ASSET", "CRITICAL",
        "Registry market identifier matches exactly one listed Hyperliquid "
        "perp in metaAndAssetCtxs (no ambiguity, no case-folded match).",
    ),
    CriticalCheck(
        "MARKET_AVAILABILITY", "MARKET_SUSPENSION", "CRITICAL",
        "Asset context present with positive mark and oracle price, and the "
        "l2Book has both a bid and an ask side.",
    ),
    CriticalCheck(
        "MARKET_SUSPENSION", "MARKET_SUSPENSION", "CRITICAL",
        "Universe entry is not flagged isDelisted.",
    ),
    CriticalCheck(
        "PRICE_INTEGRITY", "PRICE_INTEGRITY_RISK", "CRITICAL",
        "Mark price, mid price and l2Book mid stay within the configured "
        "divergence from the oracle price.",
    ),
    CriticalCheck(
        "LIQUIDITY", "LIQUIDITY_RISK", "HIGH",
        "24h notional volume (dayNtlVlm) at or above the configured minimum.",
    ),
    CriticalCheck(
        "ORDER_BOOK_DEPTH", "MARKET_DEPTH_RISK", "HIGH",
        "Resting notional within the configured band of mid, on the thinner "
        "side, at or above the configured minimum.",
    ),
    CriticalCheck(
        "SPREAD", "SPREAD_RISK", "HIGH",
        "Best bid/ask spread in basis points at or below the configured "
        "maximum.",
    ),
    CriticalCheck(
        "EXECUTION_FEASIBILITY", "SLIPPAGE_RISK", "HIGH",
        "A reference notional can be filled on each side from the visible "
        "book within the configured slippage from mid.",
    ),
)

CRITICAL_CHECK_NAMES: tuple[str, ...] = tuple(c.name for c in CRITICAL_CHECKS)
CHECKS_BY_NAME = {c.name: c for c in CRITICAL_CHECKS}
CRITICAL_COVERAGE_CATEGORIES: tuple[str, ...] = tuple(
    dict.fromkeys(c.category for c in CRITICAL_CHECKS)
)
NON_CRITICAL_CATEGORIES: tuple[str, ...] = tuple(
    c for c in RISK_CATEGORIES if c not in CRITICAL_COVERAGE_CATEGORIES
)

# Categories that need an external source (security feeds, scam lists,
# manipulation analysis) are NOT_CONFIGURED in V1. A credible warning in one
# of them, from any source, remains a hard blocker (Master §22).
EXTERNAL_ONLY_HARD_FLAG_CATEGORIES = (
    "MARKET_MANIPULATION_RISK",
    "SECURITY_RISK",
    "EXTERNAL_SCAM_WARNING",
)

# risk_coverage.status written by a signed, reviewed certification. The
# former caller-supplied value RISK_COVERAGE_COMPLETE is NOT accepted: it did
# not come from verified collector evidence or an authenticated reviewer.
CRITICAL_COVERAGE_VERIFIED = "CRITICAL_COVERAGE_VERIFIED"
LEGACY_COVERAGE_COMPLETE = "RISK_COVERAGE_COMPLETE"
CERTIFIED_COVERAGE_STATUSES = (CRITICAL_COVERAGE_VERIFIED,)

# Policy approval. A policy version is approved for Mainnet only by a
# reviewed code change adding it here; there is deliberately no environment
# switch. asset-risk-v1.0.0 is provisionally accepted for SHADOW testing only
# (product owner, 2026-12-10).
SHADOW = "SHADOW"
MAINNET = "MAINNET"
APPROVAL_SCOPES = (SHADOW, MAINNET)
SHADOW_APPROVED_POLICY_VERSIONS: frozenset[str] = frozenset({"asset-risk-v1.0.0"})
MAINNET_APPROVED_POLICY_VERSIONS: frozenset[str] = frozenset()


def policy_approved_for(scope: str, version: str = None) -> bool:
    version = version or RISK_POLICY_VERSION
    if scope == MAINNET:
        return version in MAINNET_APPROVED_POLICY_VERSIONS
    if scope == SHADOW:
        return version in SHADOW_APPROVED_POLICY_VERSIONS
    return False
RISK_COVERAGE_INCOMPLETE = "RISK_COVERAGE_INCOMPLETE"

# Internal per-category status -> Master §21 coverage vocabulary.
#   VERIFIED / FAILED: a configured check ran and produced current evidence
#   (FAILED means it detected a risk condition) -> SUPPORTED.
COVERAGE_VOCABULARY = {
    "VERIFIED": "SUPPORTED",
    "FAILED": "SUPPORTED",
    "STALE": "NOT_AVAILABLE",
    "NOT_AVAILABLE": "NOT_AVAILABLE",
    "NOT_CONFIGURED": "NOT_CONFIGURED",
    "MISSING": "NOT_CONFIGURED",
}


@dataclass(frozen=True)
class AssetRiskPolicy:
    """Env-overridable policy thresholds (FOMOCOPY_ASSET_RISK_<NAME>)."""

    evidence_ttl_seconds: int = 300
    certification_ttl_seconds: int = 86400
    max_assets_per_run: int = 10
    source_time_max_skew_seconds: int = 60
    price_divergence_soft_bps: int = 100
    price_divergence_hard_bps: int = 500
    min_day_notional_volume_usd: int = 1_000_000
    depth_band_bps: int = 100
    min_depth_notional_usd: int = 50_000
    max_spread_bps: int = 20
    hard_spread_bps: int = 200
    reference_notional_usd: int = 10_000
    max_slippage_bps: int = 50

    def as_dict(self) -> dict:
        return {f.name: getattr(self, f.name) for f in fields(self)}


def load_policy(environ: dict[str, str] | None = None) -> AssetRiskPolicy:
    """Read overrides; invalid or inconsistent values keep safe defaults."""
    env = os.environ if environ is None else environ
    values: dict[str, int] = {}
    for item in fields(AssetRiskPolicy):
        raw = env.get(f"FOMOCOPY_ASSET_RISK_{item.name.upper()}")
        if raw is None or not str(raw).strip():
            continue
        try:
            value = int(str(raw).strip())
        except ValueError:
            LOG.warning("Ignoring invalid asset risk policy value %s", item.name)
            continue
        if value <= 0:
            LOG.warning("Ignoring non-positive asset risk policy value %s", item.name)
            continue
        values[item.name] = value
    policy = AssetRiskPolicy(**values)
    if (
        policy.price_divergence_soft_bps >= policy.price_divergence_hard_bps
        or policy.max_spread_bps >= policy.hard_spread_bps
    ):
        LOG.warning("Soft thresholds must be below hard thresholds; using defaults")
        policy = AssetRiskPolicy()
    return policy


def coverage_level(category_statuses: dict[str, str]) -> str:
    """Overall Master §21 coverage level from per-category statuses.

    SUPPORTED only when every category has current evidence; NOT_AVAILABLE
    when a critical category lacks it; otherwise PARTIALLY_SUPPORTED.
    """
    vocab = {c: COVERAGE_VOCABULARY.get(category_statuses.get(c, "MISSING"),
                                        "NOT_CONFIGURED")
             for c in RISK_CATEGORIES}
    if all(v == "SUPPORTED" for v in vocab.values()):
        return "SUPPORTED"
    if any(vocab[c] != "SUPPORTED" for c in CRITICAL_COVERAGE_CATEGORIES):
        return "NOT_AVAILABLE"
    return "PARTIALLY_SUPPORTED"
