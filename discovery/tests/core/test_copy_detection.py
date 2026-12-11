from datetime import timedelta

from discovery.core.copy_detection import (
    CopyLabel,
    DirectEvidence,
    DirectEvidenceType,
    infer_copy_relationship,
)
from discovery.core.evidence import EvidenceSource
from discovery.core.identity import Chain, WalletRef

from .factory import T0, evm_addr, fixture_evidence, perp_event, sol_addr

COINS = ["BTC", "ETH", "SOL", "HYPE"]


def W(label):
    return WalletRef.of(Chain.HYPERCORE_MAINNET, evm_addr(label))


LEADER, FOLLOWER = W("leader"), W("follower")


def cycle_start(i):
    # Irregular spacing so the circular-shift null model is not fooled by periodicity.
    return T0 + timedelta(hours=5 * i, seconds=(i * i * 137) % 3600)


def copy_cycles(
    leader,
    follower,
    n,
    *,
    lag=lambda i: 8 + (i % 5) * 3,
    ratio=0.1,
    mirror_exits=True,
    follower_noise=0,
):
    L, F = [], []
    for i in range(n):
        coin = COINS[i % len(COINS)]
        t = cycle_start(i)
        side = 1 if i % 3 else -1
        size = 2 + (i % 4)
        fsize = size * ratio * (1 + ((i % 3) - 1) * 0.04)
        d = timedelta(seconds=lag(i))
        L += [
            perp_event(leader, coin, t, 0, side * size),
            perp_event(leader, coin, t + timedelta(hours=1), side * size, side * size / 2),
            perp_event(leader, coin, t + timedelta(hours=2), side * size / 2, 0),
        ]
        F.append(perp_event(follower, coin, t + d, 0, side * fsize))
        if mirror_exits:
            F += [
                perp_event(
                    follower,
                    coin,
                    t + timedelta(hours=1) + d,
                    side * fsize,
                    side * fsize / 2,
                ),
                perp_event(follower, coin, t + timedelta(hours=2) + d, side * fsize / 2, 0),
            ]
    for j in range(follower_noise):
        t = cycle_start(j) + timedelta(hours=3, minutes=17)
        F += [
            perp_event(follower, "DOGE", t, 0, 10),
            perp_event(follower, "DOGE", t + timedelta(minutes=30), 10, 0),
        ]
    return L, F


def unrelated_population(n=6, cycles=8):
    pop = {}
    for k in range(n):
        w = W(f"pop{k}")
        evs = []
        for i in range(cycles):
            t = cycle_start(i) + timedelta(hours=2, minutes=40 + k)
            evs += [
                perp_event(w, COINS[(i + k) % 4], t, 0, 1),
                perp_event(w, COINS[(i + k) % 4], t + timedelta(minutes=20), 1, 0),
            ]
        pop[w.key] = evs
    return pop


def test_true_copier_is_strongly_supported_but_not_confirmed():
    L, F = copy_cycles(LEADER, FOLLOWER, 20, follower_noise=3)
    r = infer_copy_relationship(
        LEADER,
        FOLLOWER,
        L,
        F,
        coverage_complete=True,
        population_events=unrelated_population(),
    )
    assert r.label is CopyLabel.COPY_RELATIONSHIP_STRONGLY_SUPPORTED, (
        r.features,
        r.reasons,
    )
    assert not r.may_be_called_confirmed_copier
    assert "correlation only: not a confirmed copier" in r.reasons
    assert r.features["matched_entries"] == 20
    assert r.features["null_p_value"] <= 0.01
    assert abs(r.features["size_ratio_median"] - 0.1) < 0.01


def test_strong_needs_population_baseline():
    L, F = copy_cycles(LEADER, FOLLOWER, 20)
    r = infer_copy_relationship(LEADER, FOLLOWER, L, F, coverage_complete=True)
    assert r.label is CopyLabel.COPY_RELATIONSHIP_SUSPECTED
    assert any("no population baseline" in c for c in r.counter_evidence)


def test_direct_evidence_confirms_only_from_allowed_source():
    L, F = copy_cycles(LEADER, FOLLOWER, 3)
    label_only = DirectEvidence(
        DirectEvidenceType.PLATFORM_OFFICIAL_COPY_RECORD,
        LEADER,
        FOLLOWER,
        fixture_evidence(EvidenceSource.THIRD_PARTY_LABEL, "dashboard says copier", {"a": 1}),
        "none",
    )
    r = infer_copy_relationship(
        LEADER, FOLLOWER, L, F, coverage_complete=True, direct_evidence=[label_only]
    )
    assert r.label is CopyLabel.INSUFFICIENT_DATA
    assert r.counter_evidence

    wrong_pair = DirectEvidence(
        DirectEvidenceType.ONCHAIN_COPY_PROGRAM_ACCOUNT,
        LEADER,
        W("someone-else"),
        fixture_evidence(EvidenceSource.SOLANA_RPC_FINALIZED, "rpc:getAccountInfo", {"a": 2}),
        "decoded",
    )
    good = DirectEvidence(
        DirectEvidenceType.ONCHAIN_COPY_PROGRAM_ACCOUNT,
        LEADER,
        FOLLOWER,
        fixture_evidence(EvidenceSource.SOLANA_RPC_FINALIZED, "rpc:getAccountInfo", {"a": 3}),
        "copy-program account decoded; leader and follower fields match",
    )
    r2 = infer_copy_relationship(
        LEADER,
        FOLLOWER,
        L,
        F,
        coverage_complete=True,
        direct_evidence=[wrong_pair, good],
    )
    assert r2.label is CopyLabel.CONFIRMED_BY_DIRECT_EVIDENCE
    assert r2.may_be_called_confirmed_copier
    assert r2.direct_evidence_ids == [good.evidence.evidence_id]


def test_insufficient_and_incomplete_data():
    L, F = copy_cycles(LEADER, FOLLOWER, 4)
    assert (
        infer_copy_relationship(LEADER, FOLLOWER, L, F, coverage_complete=True).label
        is CopyLabel.INSUFFICIENT_DATA
    )
    L, F = copy_cycles(LEADER, FOLLOWER, 20)
    r = infer_copy_relationship(LEADER, FOLLOWER, L, F, coverage_complete=False)
    assert r.label is CopyLabel.INSUFFICIENT_DATA


def test_follower_that_actually_leads_is_not_a_copier():
    L, F = copy_cycles(LEADER, FOLLOWER, 20, lag=lambda i: -10)
    r = infer_copy_relationship(LEADER, FOLLOWER, L, F, coverage_complete=True)
    assert r.label is CopyLabel.INSUFFICIENT_DATA
    assert r.features["reverse_matches"] >= 15


def test_common_driver_without_order_is_only_similar():
    # Both react to the same 'news' with no consistent order.
    L, F = [], []
    for i in range(20):
        t = cycle_start(i)
        coin = COINS[i % 4]
        lo, fo = (0, 15) if i % 2 else (15, 0)
        L += [
            perp_event(LEADER, coin, t + timedelta(seconds=lo), 0, 1),
            perp_event(LEADER, coin, t + timedelta(hours=1), 1, 0),
        ]
        F += [
            perp_event(FOLLOWER, coin, t + timedelta(seconds=fo), 0, 1),
            perp_event(FOLLOWER, coin, t + timedelta(hours=1, seconds=5), 1, 0),
        ]
    r = infer_copy_relationship(LEADER, FOLLOWER, L, F, coverage_complete=True)
    assert r.label is CopyLabel.SIMILAR_ACTIVITY
    assert abs(r.features["lead_lag_asymmetry"]) < 0.3


def test_news_crowd_is_detected_with_population():
    # Leader is merely the fastest of many wallets reacting to the same events.
    L, F = copy_cycles(LEADER, FOLLOWER, 20, lag=lambda i: 12)
    pop = {}
    for k in range(8):
        w = W(f"crowd{k}")
        evs = []
        for i in range(20):
            t = cycle_start(i)
            coin, side, size = COINS[i % 4], (1 if i % 3 else -1), 1
            evs += [
                perp_event(w, coin, t + timedelta(seconds=2 + k), 0, side * size),
                perp_event(
                    w,
                    coin,
                    t + timedelta(hours=1, seconds=2 + k),
                    side * size,
                    side * size / 2,
                ),
                perp_event(w, coin, t + timedelta(hours=2, seconds=2 + k), side * size / 2, 0),
            ]
        pop[w.key] = evs
    without = infer_copy_relationship(LEADER, FOLLOWER, L, F, coverage_complete=True)
    assert without.label is CopyLabel.COPY_RELATIONSHIP_SUSPECTED  # false positive risk
    r = infer_copy_relationship(
        LEADER, FOLLOWER, L, F, coverage_complete=True, population_events=pop
    )
    assert r.label is CopyLabel.SIMILAR_ACTIVITY
    assert r.features["alternative_explainers"] == 8


def test_co_copier_caps_at_suspected():
    L, F = copy_cycles(LEADER, FOLLOWER, 20, lag=lambda i: 12)
    other = W("co-copier")
    _, X = copy_cycles(LEADER, other, 20, lag=lambda i: 5)
    pop = {other.key: X, **unrelated_population()}
    r = infer_copy_relationship(
        LEADER, FOLLOWER, L, F, coverage_complete=True, population_events=pop
    )
    assert r.label is CopyLabel.COPY_RELATIONSHIP_SUSPECTED
    assert r.features["strong_checks"]["leader_specific"] is False


def test_same_instant_is_ambiguous_and_never_counts():
    L, F = copy_cycles(LEADER, FOLLOWER, 20, lag=lambda i: 0)
    r = infer_copy_relationship(LEADER, FOLLOWER, L, F, coverage_complete=True)
    assert r.features["matched_entries"] == 0
    assert r.features["ambiguous_same_instant"] >= 20


def test_solana_same_slot_uses_in_block_order_only_when_known():
    sl, sf = (WalletRef.of(Chain.SOLANA_MAINNET, sol_addr(x)) for x in ("sl", "sf"))
    mint = sol_addr("m")
    L, F, F2 = [], [], []
    for i in range(6):
        t = cycle_start(i)
        L.append(
            perp_event(
                sl,
                mint,
                t,
                0,
                100,
                chain=Chain.SOLANA_MAINNET,
                block_ref=f"slot:{i}",
                order_hint=3,
            )
        )
        F.append(
            perp_event(
                sf,
                mint,
                t,
                0,
                10,
                chain=Chain.SOLANA_MAINNET,
                block_ref=f"slot:{i}",
                order_hint=9,
            )
        )
        F2.append(
            perp_event(
                sf,
                mint,
                t,
                0,
                10,
                chain=Chain.SOLANA_MAINNET,
                block_ref=f"slot:{i}",
                order_hint=-1,
            )
        )
    assert (
        infer_copy_relationship(sl, sf, L, F, coverage_complete=True).features["matched_entries"]
        == 6
    )
    r = infer_copy_relationship(sl, sf, L, F2, coverage_complete=True)
    assert r.features["matched_entries"] == 0 and r.features["ambiguous_same_instant"] == 6


def test_cross_chain_same_symbol_never_matches():
    sf = WalletRef.of(Chain.SOLANA_MAINNET, sol_addr("sf"))
    L, _ = copy_cycles(LEADER, FOLLOWER, 10)
    F = [
        perp_event(
            sf,
            sol_addr("fake-SOL"),
            e.occurred_at + timedelta(seconds=5),
            0,
            1,
            chain=Chain.SOLANA_MAINNET,
        )
        for e in L
        if e.opens_or_adds
    ]
    r = infer_copy_relationship(LEADER, sf, L, F, coverage_complete=True)
    assert r.features["matched_entries"] == 0


def test_unverified_events_are_excluded():
    L, F = copy_cycles(LEADER, FOLLOWER, 20)
    for e in F:
        e.extra["consistency"] = "UNVERIFIED"
    r = infer_copy_relationship(LEADER, FOLLOWER, L, F, coverage_complete=True)
    assert r.label is CopyLabel.INSUFFICIENT_DATA


def test_observation_window_is_30_days_and_policy_is_provisional():
    from discovery.core.copy_detection import POLICY_VERSION, CopyPolicy

    assert POLICY_VERSION == "copy-inference-0.1.0-provisional"
    assert CopyPolicy().observation_window == timedelta(days=30)
    L, F = copy_cycles(LEADER, FOLLOWER, 20)
    late = max(e.occurred_at for e in L + F) + timedelta(days=40)
    r = infer_copy_relationship(LEADER, FOLLOWER, L, F, coverage_complete=True, as_of=late)
    assert r.features["leader_entries"] == 0
    assert r.label is CopyLabel.INSUFFICIENT_DATA
