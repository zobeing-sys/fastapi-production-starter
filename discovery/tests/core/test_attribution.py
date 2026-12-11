from discovery.core.evidence import (
    AppAddress,
    AppRegistry,
    AttributionLevel,
    EvidenceSource,
    OwnershipSource,
    TradeLinkRecord,
    assess_attribution,
)
from discovery.core.solana_pump import KNOWN_PROTOCOL_PROGRAMS, PUMP_PROGRAM_ID

from .factory import fixture_evidence

HL = "hypercore:mainnet"
BUILDER = "0xb838e4d1c8bcf71fa8e63299d5aa3258c83d6adb"  # listed for fomo by DefiLlama (third party)
DEFILLAMA = "https://github.com/DefiLlama/dimension-adapters/blob/master/factory/hyperliquid.ts"
ACT = fixture_evidence(EvidenceSource.HYPERLIQUID_INFO_API, "info:userFillsByTime", {"tid": 7})


def _registry(ownership):
    return AppRegistry([AppAddress("FOMO", HL, BUILDER, "hl_builder", ownership, DEFILLAMA)])


def _link(trade_ref="tid:7", source=EvidenceSource.HYPERLIQUID_BUILDER_FILLS_FILE):
    return TradeLinkRecord(
        HL,
        trade_ref,
        BUILDER,
        "hl_builder",
        fixture_evidence(source, "stats-data builder_fills csv", {"tid": 7, "builder": BUILDER}),
    )


def _assess(**kw):
    base = dict(
        chain_value=HL,
        trade_ref="tid:7",
        activity_evidence=ACT,
        builder_fee=None,
        link_records=[],
        program_ids_in_tx=[],
        known_protocol_programs={},
        platform_listing_apps=[],
        registry=_registry(OwnershipSource.THIRD_PARTY),
    )
    base.update(kw)
    return assess_attribution(**base)


def test_plain_fill_is_only_onchain_activity():
    a = _assess()
    assert a.headline is AttributionLevel.VERIFIED_ONCHAIN_ACTIVITY
    assert a.execution_app is None


def test_builder_fee_alone_never_names_an_app():
    a = _assess(builder_fee="0.05")
    assert a.execution_app is None
    assert not a.execution_app_verified
    assert any("does not name" in r or "do not name" in r for r in a.reasons)


def test_builder_record_with_third_party_owner_stays_unverified():
    a = _assess(builder_fee="0.05", link_records=[_link()])
    assert a.headline is AttributionLevel.UNVERIFIED_EXECUTION_APPLICATION
    assert a.execution_app == "FOMO" and not a.execution_app_verified
    assert f"hl_builder:{BUILDER}" in a.verified_protocols


def test_builder_record_with_official_owner_is_verified():
    a = _assess(link_records=[_link()], registry=_registry(OwnershipSource.OFFICIAL))
    assert a.headline is AttributionLevel.VERIFIED_PROTOCOL_INTERACTION
    assert a.execution_app_verified


def test_record_for_other_trade_or_weak_source_is_ignored():
    official = _registry(OwnershipSource.OFFICIAL)
    a = _assess(link_records=[_link(trade_ref="tid:8")], registry=official)
    assert not a.execution_app_verified
    b = _assess(link_records=[_link(source=EvidenceSource.INDEXER)], registry=official)
    assert not b.execution_app_verified


def test_platform_listing_never_verifies_a_trade():
    a = _assess(platform_listing_apps=["FOMO"])
    assert a.headline is AttributionLevel.UNVERIFIED_EXECUTION_APPLICATION
    assert not a.execution_app_verified
    no_act = _assess(activity_evidence=None, platform_listing_apps=["FOMO"])
    assert not no_act.onchain_activity_verified


def test_pump_program_is_verified_protocol_interaction():
    a = _assess(
        chain_value="solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp",
        trade_ref="sig1",
        activity_evidence=fixture_evidence(EvidenceSource.SOLANA_RPC_FINALIZED, "rpc", {"s": 1}),
        program_ids_in_tx=[PUMP_PROGRAM_ID],
        known_protocol_programs=KNOWN_PROTOCOL_PROGRAMS,
    )
    assert a.headline is AttributionLevel.VERIFIED_PROTOCOL_INTERACTION
    assert a.execution_app is None


def test_confirmed_commitment_is_not_authoritative():
    a = _assess(activity_evidence=fixture_evidence(EvidenceSource.SOLANA_RPC_CONFIRMED, "rpc", {}))
    assert not a.onchain_activity_verified
    assert a.headline is None
