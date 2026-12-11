"""Evidence-based protocol / application attribution and platform data status.

FOMO: the two builder addresses below come only from a third party (DefiLlama adapter),
so they are registered with ``OwnershipSource.THIRD_PARTY``. A trade can therefore never be
*verified* as submitted through FOMO until FOMO confirms the addresses in writing (RB-3).

INVO / Involio: no builder address, no API, no authorized feed -> nothing is registered and
every INVO field is ``NOT_AVAILABLE``.

Platform profiles (FOMO, INVO) are never scraped (FOMO Terms §16, Involio Terms §5.2). A
profile-to-wallet link exists only through the opt-in verification flow (``discovery.opt_in``).
"""

from __future__ import annotations

import csv
import io
from datetime import UTC, datetime

from discovery.core.events import ActivityEvent
from discovery.core.evidence import (
    AppAddress,
    AppRegistry,
    Evidence,
    EvidenceSource,
    OwnershipSource,
    TradeLinkRecord,
    assess_attribution,
)
from discovery.core.identity import Chain, WalletRef
from discovery.core.solana_pump import KNOWN_PROTOCOL_PROGRAMS, PUMP_PROGRAM_ID
from discovery.store import DiscoveryStore

NOT_AVAILABLE = "NOT_AVAILABLE"
DEFILLAMA_SOURCE = (
    "https://github.com/DefiLlama/dimension-adapters/blob/master/factory/hyperliquid.ts"
)


def default_registry() -> AppRegistry:
    hl = Chain.HYPERCORE_MAINNET.value
    return AppRegistry([
        AppAddress("FOMO", hl, "0xb838e4d1c8bcf71fa8e63299d5aa3258c83d6adb", "hl_builder",
                   OwnershipSource.THIRD_PARTY, DEFILLAMA_SOURCE),
        AppAddress("FOMO", hl, "0x2a2b6b093a9813fbd8cddae800c3d17d46460d17", "hl_builder",
                   OwnershipSource.THIRD_PARTY, DEFILLAMA_SOURCE),
    ])


PROTOCOL_PROGRAM_FOR = {
    "pump.fun-bonding-curve": PUMP_PROGRAM_ID,
}


def attribute_event(
    store: DiscoveryStore, event: ActivityEvent, registry: AppRegistry | None = None
) -> dict:
    registry = registry or default_registry()
    chain = event.source.chain_value
    trade_ref = event.source.component if chain == Chain.HYPERCORE_MAINNET.value \
        else event.source.tx_id
    links = []
    for row in store.builder_links(chain, trade_ref):
        ev = Evidence(
            source=EvidenceSource(row["source"]),
            stands_in_for=EvidenceSource(row["effective_source"])
            if row["source"] == EvidenceSource.FIXTURE.value else None,
            method=row["method"],
            retrieved_at=datetime.fromisoformat(row["retrieved_at"]),
            payload={},
        )
        links.append(TradeLinkRecord(chain, trade_ref, row["builder"], "hl_builder", ev))
    program = PROTOCOL_PROGRAM_FOR.get(event.protocol)
    a = assess_attribution(
        chain_value=chain,
        trade_ref=trade_ref,
        activity_evidence=event.evidence,
        builder_fee=event.extra.get("builder_fee"),
        link_records=links,
        program_ids_in_tx=[program] if program else [],
        known_protocol_programs=KNOWN_PROTOCOL_PROGRAMS,
        platform_listing_apps=[],  # no authorized listing source exists (FOMO/INVO)
        registry=registry,
    )
    return {
        "headline": a.headline.value if a.headline else None,
        "execution_app": a.execution_app,
        "execution_app_verified": a.execution_app_verified,
        "protocols": a.verified_protocols,
        "reasons": a.reasons,
    }


def platform_status(store: DiscoveryStore, wallet: WalletRef, now: float | None = None) -> dict:
    """What is known about platform identities for this wallet. Never inferred."""
    now = now if now is not None else datetime.now(UTC).timestamp()
    rows = store.db.execute(
        "SELECT platform, handle, valid_until, method FROM optin_verifications "
        "WHERE wallet_key = ? AND valid_until > ? ORDER BY verified_at DESC",
        (wallet.key, now),
    ).fetchall()
    links = {r["platform"]: {"handle": r["handle"], "method": r["method"],
                             "valid_until": datetime.fromtimestamp(r["valid_until"], UTC)
                             .isoformat()} for r in rows}
    return {
        "fomo_profile": NOT_AVAILABLE,
        "fomo_profile_wallet_link": links.get("FOMO", NOT_AVAILABLE),
        "invo_profile": NOT_AVAILABLE,
        "invo_profile_wallet_link": links.get("INVO", NOT_AVAILABLE),
        "invo_execution": NOT_AVAILABLE,
        "note": "Platform data is NOT_AVAILABLE unless authorized; links only via opt-in "
                "verification (no scraping, no inferred links).",
    }


class BuilderFillsFormatUnverified(RuntimeError):
    pass


def import_builder_fills_csv(
    store: DiscoveryStore,
    builder: str,
    csv_text: str,
    *,
    column_map: dict[str, str] | None,
    source_url: str,
    retrieved_at: datetime,
) -> int:
    """Import an already-decompressed Hyperliquid builder-fills CSV.

    The file format has NOT been verified (the host is blocked in the build sandbox), so the
    caller must pass an explicit ``column_map`` with at least ``tid``. Without it, or when a
    mapped column is missing, nothing is imported (fail closed).
    """
    if not column_map or "tid" not in column_map:
        raise BuilderFillsFormatUnverified("builder-fills column layout not verified")
    builder = WalletRef.of(Chain.HYPERCORE_MAINNET, builder).address
    reader = csv.DictReader(io.StringIO(csv_text))
    missing = [c for c in column_map.values() if c not in (reader.fieldnames or [])]
    if missing:
        raise BuilderFillsFormatUnverified(f"columns missing: {missing}")
    n = 0
    for row in reader:
        tid = row[column_map["tid"]].strip()
        if not tid.isdigit():
            continue
        ev = Evidence(
            source=EvidenceSource.HYPERLIQUID_BUILDER_FILLS_FILE,
            method=f"builder_fills:{source_url}",
            retrieved_at=retrieved_at,
            payload={"builder": builder, **{k: row[v] for k, v in column_map.items()}},
        )
        store.add_builder_link(Chain.HYPERCORE_MAINNET.value, f"tid:{tid}", builder, ev)
        n += 1
    return n
