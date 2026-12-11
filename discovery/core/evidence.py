"""Evidence provenance and protocol / application attribution.

Four claim categories are kept apart (user requirement, Task 1):

* VERIFIED_ONCHAIN_ACTIVITY: the wallet did this trade (finalized chain data or the
  venue's own fill record).
* VERIFIED_PROTOCOL_INTERACTION: the trade went through a specific program or builder
  address, proven by a per-trade record (pump.fun program in the tx; a Hyperliquid builder
  fill record containing this exact trade id).
* PLATFORM_LISTING: the wallet appears on a platform's public page or leaderboard. This is a
  statement about the wallet, never about any trade.
* UNVERIFIED_EXECUTION_APPLICATION: we suspect which app submitted the trade but cannot prove
  it. This is the DEFAULT for every app claim.

The rule this module enforces: a Hyperliquid trade is never attributed to FOMO (or any app)
without a per-trade record that links that exact trade to an address the app OFFICIALLY
owns. A builderFee on a fill proves *some* builder was used, not which one. A third-party
label (for example DefiLlama's builder list) proves nothing about ownership.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any


class EvidenceSource(StrEnum):
    HYPERLIQUID_INFO_API = "HYPERLIQUID_INFO_API"
    HYPERLIQUID_WS_PUBLIC = "HYPERLIQUID_WS_PUBLIC"
    HYPERLIQUID_BUILDER_FILLS_FILE = "HYPERLIQUID_BUILDER_FILLS_FILE"
    SOLANA_RPC_FINALIZED = "SOLANA_RPC_FINALIZED"
    SOLANA_RPC_CONFIRMED = "SOLANA_RPC_CONFIRMED"  # not final: never authoritative
    INDEXER = "INDEXER"  # Helius / Birdeye / Nansen etc: derived, cross-check only
    PLATFORM_PUBLIC_PAGE = "PLATFORM_PUBLIC_PAGE"
    THIRD_PARTY_LABEL = "THIRD_PARTY_LABEL"
    FIXTURE = "FIXTURE"


AUTHORITATIVE_ACTIVITY_SOURCES = {
    EvidenceSource.HYPERLIQUID_INFO_API,
    EvidenceSource.HYPERLIQUID_WS_PUBLIC,
    EvidenceSource.SOLANA_RPC_FINALIZED,
}


@dataclass(frozen=True)
class Evidence:
    source: EvidenceSource
    method: str  # e.g. 'info:userFillsByTime', 'rpc:getTransaction(finalized)'
    retrieved_at: datetime
    payload: dict[str, Any]
    # When the payload came from a fixture we still record what it stands in for.
    stands_in_for: EvidenceSource | None = None

    @property
    def raw_sha256(self) -> str:
        blob = json.dumps(self.payload, sort_keys=True, separators=(",", ":"), default=str)
        return hashlib.sha256(blob.encode()).hexdigest()

    @property
    def evidence_id(self) -> str:
        head = f"{self.source.value}|{self.method}|{self.raw_sha256}"
        return "ev_" + hashlib.sha256(head.encode()).hexdigest()[:24]

    @property
    def effective_source(self) -> EvidenceSource:
        return self.stands_in_for if self.source is EvidenceSource.FIXTURE else self.source


class AttributionLevel(StrEnum):
    VERIFIED_ONCHAIN_ACTIVITY = "VERIFIED_ONCHAIN_ACTIVITY"
    VERIFIED_PROTOCOL_INTERACTION = "VERIFIED_PROTOCOL_INTERACTION"
    PLATFORM_LISTING = "PLATFORM_LISTING"
    UNVERIFIED_EXECUTION_APPLICATION = "UNVERIFIED_EXECUTION_APPLICATION"


class OwnershipSource(StrEnum):
    OFFICIAL = "OFFICIAL"  # published by the app itself (docs, signed statement)
    THIRD_PARTY = "THIRD_PARTY"  # e.g. DefiLlama adapter, analytics dashboards
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True)
class AppAddress:
    """An address (HL builder, Solana program, fee account) believed to belong to an app."""

    app: str
    chain_value: str
    address: str
    role: str  # 'hl_builder' | 'solana_program' | 'solana_fee_account'
    ownership: OwnershipSource
    source_url: str


@dataclass
class AppRegistry:
    entries: list[AppAddress] = field(default_factory=list)

    def lookup(self, chain_value: str, address: str) -> list[AppAddress]:
        return [e for e in self.entries if e.chain_value == chain_value and e.address == address]


@dataclass(frozen=True)
class TradeLinkRecord:
    """A per-trade record linking one exact trade to a builder / program / fee account."""

    chain_value: str
    trade_ref: str  # HL: 'tid:<tid>' ; Solana: '<signature>'
    linked_address: str
    role: str
    evidence: Evidence


@dataclass
class AttributionAssessment:
    headline: AttributionLevel | None
    onchain_activity_verified: bool
    verified_protocols: list[str]
    platform_listings: list[str]
    execution_app: str | None
    execution_app_verified: bool
    reasons: list[str]


def assess_attribution(
    *,
    chain_value: str,
    trade_ref: str,
    activity_evidence: Evidence | None,
    builder_fee: str | None,
    link_records: list[TradeLinkRecord],
    program_ids_in_tx: list[str],
    known_protocol_programs: dict[str, str],
    platform_listing_apps: list[str],
    registry: AppRegistry,
) -> AttributionAssessment:
    reasons: list[str] = []
    onchain = bool(
        activity_evidence and activity_evidence.effective_source in AUTHORITATIVE_ACTIVITY_SOURCES
    )
    if not onchain:
        reasons.append("activity not from an authoritative finalized source")

    protocols: list[str] = []
    for pid in program_ids_in_tx:
        if pid in known_protocol_programs:
            protocols.append(f"{known_protocol_programs[pid]} ({pid})")

    exec_app: str | None = None
    exec_verified = False
    exact_links = [
        r
        for r in link_records
        if r.chain_value == chain_value
        and r.trade_ref == trade_ref
        and r.evidence.effective_source
        in (
            EvidenceSource.HYPERLIQUID_BUILDER_FILLS_FILE,
            EvidenceSource.SOLANA_RPC_FINALIZED,
        )
    ]
    for rec in exact_links:
        protocols.append(f"{rec.role}:{rec.linked_address}")
        owners = registry.lookup(chain_value, rec.linked_address)
        official = [o for o in owners if o.ownership is OwnershipSource.OFFICIAL]
        if official:
            exec_app, exec_verified = official[0].app, True
            reasons.append(f"trade linked to {rec.linked_address}, officially owned by {exec_app}")
        elif owners:
            exec_app = owners[0].app
            reasons.append(
                f"trade linked to {rec.linked_address}; ownership by {exec_app} is "
                f"{owners[0].ownership.value} only ({owners[0].source_url})"
            )
        else:
            reasons.append(f"trade linked to {rec.linked_address}; owner unknown")

    if builder_fee and not exact_links:
        reasons.append(
            "fill carries builderFee: some builder was used, but fills do not name the builder"
        )

    if platform_listing_apps:
        reasons.append(
            "wallet listed on "
            + ", ".join(platform_listing_apps)
            + " (wallet-level, not trade-level)"
        )
        if exec_app is None:
            exec_app = platform_listing_apps[0]

    if exec_verified:
        headline = AttributionLevel.VERIFIED_PROTOCOL_INTERACTION
    elif exec_app is not None:
        headline = AttributionLevel.UNVERIFIED_EXECUTION_APPLICATION
    elif protocols:
        headline = AttributionLevel.VERIFIED_PROTOCOL_INTERACTION
    elif platform_listing_apps:
        headline = AttributionLevel.PLATFORM_LISTING
    elif onchain:
        headline = AttributionLevel.VERIFIED_ONCHAIN_ACTIVITY
    else:
        headline = None

    return AttributionAssessment(
        headline=headline,
        onchain_activity_verified=onchain,
        verified_protocols=protocols,
        platform_listings=list(platform_listing_apps),
        execution_app=exec_app,
        execution_app_verified=exec_verified,
        reasons=reasons,
    )
