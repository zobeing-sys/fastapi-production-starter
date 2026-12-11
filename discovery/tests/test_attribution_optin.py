from datetime import UTC, datetime

import pytest

from discovery.attribution import (
    NOT_AVAILABLE,
    BuilderFillsFormatUnverified,
    attribute_event,
    default_registry,
    import_builder_fills_csv,
    platform_status,
)
from discovery.core.evidence import EvidenceSource
from discovery.core.hyperliquid_normalizer import normalize_fill
from discovery.core.identity import Chain, WalletRef
from discovery.opt_in import (
    CHALLENGE_TTL_S,
    MAX_ACTIVE_CHALLENGES,
    VERIFICATION_VALIDITY_S,
    ChallengeError,
    ChallengeService,
)

from .core.factory import T0, evm_addr, fixture_evidence, hl_fill, sol_addr
from .helpers import Clock, store_at

FOMO_BUILDER = "0xb838e4d1c8bcf71fa8e63299d5aa3258c83d6adb"
HLW = WalletRef.of(Chain.HYPERCORE_MAINNET, evm_addr("attr-w"))
SOLW = WalletRef.of(Chain.SOLANA_MAINNET, sol_addr("attr-s"))


def hl_event(tid=77):
    f = hl_fill(coin="ETH", side="B", sz=1, px=10, start=0, t=T0, tid=tid, dir_="Open Long",
                builder_fee="0.001")
    return normalize_fill(HLW.address, f, fixture_evidence(EvidenceSource.HYPERLIQUID_INFO_API,
                                                           "info", f))


def test_fomo_builders_are_third_party_only():
    reg = default_registry()
    assert {a.address for a in reg.entries} == {
        FOMO_BUILDER, "0x2a2b6b093a9813fbd8cddae800c3d17d46460d17"}
    assert all(a.ownership.value == "THIRD_PARTY" for a in reg.entries)


def test_builder_link_to_third_party_fomo_address_stays_unverified(tmp_path):
    store = store_at(tmp_path)
    csv_text = "trade_id,user\n77,0xabc\n"
    n = import_builder_fills_csv(store, FOMO_BUILDER, csv_text, column_map={"tid": "trade_id"},
                                 source_url="fixture://builder_fills.csv",
                                 retrieved_at=datetime(2026, 12, 11, tzinfo=UTC))
    assert n == 1
    a = attribute_event(store, hl_event())
    assert a["execution_app_verified"] is False
    assert a["headline"] == "UNVERIFIED_EXECUTION_APPLICATION"


def test_builder_csv_without_verified_layout_fails_closed(tmp_path):
    store = store_at(tmp_path)
    with pytest.raises(BuilderFillsFormatUnverified):
        import_builder_fills_csv(store, FOMO_BUILDER, "tid\n1\n", column_map=None,
                                 source_url="x", retrieved_at=datetime.now(UTC))
    with pytest.raises(BuilderFillsFormatUnverified, match="missing"):
        import_builder_fills_csv(store, FOMO_BUILDER, "a,b\n1,2\n",
                                 column_map={"tid": "trade_id"}, source_url="x",
                                 retrieved_at=datetime.now(UTC))


def test_platform_data_not_available_without_opt_in(tmp_path):
    s = platform_status(store_at(tmp_path), HLW)
    for k in ("fomo_profile", "fomo_profile_wallet_link", "invo_profile",
              "invo_profile_wallet_link", "invo_execution"):
        assert s[k] == NOT_AVAILABLE


def test_opt_in_without_verifier_fails_closed_and_is_single_use(tmp_path):
    clock = Clock()
    svc = ChallengeService(store_at(tmp_path), clock=clock)
    ch = svc.issue("INVO", "@alice", SOLW)
    assert "not a transaction" in ch.message and ch.nonce in ch.message
    assert ch.expires_at - clock() == CHALLENGE_TTL_S == 1800
    with pytest.raises(ChallengeError, match="VERIFIER_UNAVAILABLE"):
        svc.complete(ch.challenge_id, "sig")
    with pytest.raises(ChallengeError, match="single use"):
        svc.complete(ch.challenge_id, "sig", verifier=lambda m, s, w: True)


def test_opt_in_expiry_max_three_and_90_day_validity(tmp_path):
    clock = Clock()
    store = store_at(tmp_path)
    svc = ChallengeService(store, clock=clock)
    chs = [svc.issue("INVO", "bob", SOLW) for _ in range(MAX_ACTIVE_CHALLENGES)]
    with pytest.raises(ChallengeError, match="too many"):
        svc.issue("INVO", "bob", WalletRef.of(Chain.SOLANA_MAINNET, sol_addr("other")))
    with pytest.raises(ChallengeError, match="too many"):
        svc.issue("FOMO", "carol", SOLW)  # per-wallet limit too
    clock.advance(CHALLENGE_TTL_S + 1)
    with pytest.raises(ChallengeError, match="EXPIRED"):
        svc.complete(chs[0].challenge_id, "sig", verifier=lambda m, s, w: True)
    ch = svc.issue("INVO", "bob", SOLW)  # expired ones no longer count
    with pytest.raises(ChallengeError, match="INVALID_SIGNATURE"):
        svc.complete(ch.challenge_id, "bad", verifier=lambda m, s, w: False)
    ch = svc.issue("INVO", "bob", SOLW)
    valid_until = svc.complete(ch.challenge_id, "good", verifier=lambda m, s, w: s == "good")
    assert valid_until - clock() == VERIFICATION_VALIDITY_S
    st = platform_status(store, SOLW, now=clock())
    assert st["invo_profile_wallet_link"]["handle"] == "bob"
    assert st["invo_execution"] == NOT_AVAILABLE  # a link never proves execution
    st = platform_status(store, SOLW, now=clock() + VERIFICATION_VALIDITY_S + 1)
    assert st["invo_profile_wallet_link"] == NOT_AVAILABLE  # re-verification required


def test_opt_in_rejects_unknown_platform(tmp_path):
    with pytest.raises(ChallengeError):
        ChallengeService(store_at(tmp_path)).issue("TWITTER", "x", SOLW)
