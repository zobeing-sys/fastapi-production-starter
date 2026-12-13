"""Regression (Phase A'): promotion counts distinct LEADER DECISIONS, not fills."""

from discovery.core.identity import Chain, WalletRef
from discovery.hl_discovery import DECISION_MERGE_MS, TradeStreamProcessor
from discovery.solana_discovery import promote_candidates

from .core.factory import evm_addr
from .helpers import store_at

HL = Chain.HYPERCORE_MAINNET
LEADER = WalletRef.of(HL, evm_addr("dec-leader"))
LEADER2 = WalletRef.of(HL, evm_addr("dec-leader-2"))
CAND = WalletRef.of(HL, evm_addr("dec-cand"))
MAKER = evm_addr("dec-maker")
T = 1_800_000_000_000
_tid = [0]


def tr(buyer, seller, t, coin="BTC"):
    _tid[0] += 1
    return {"coin": coin, "side": "B", "px": "1", "sz": "1", "time": t, "tid": _tid[0],
            "users": [buyer, seller]}


def sweep(p, t, n=50, leader=LEADER, coin="BTC"):
    """One taker order filled against n makers in the same millisecond."""
    for _ in range(n):
        p.on_trade(tr(leader.address, MAKER, t, coin))


def obs(store, cand=CAND, leader=LEADER):
    return sum(r["observations"] for r in store.candidate_rows()
               if r["candidate_key"] == cand.key and r["leader_key"] == leader.key)


def test_one_sweep_of_50_fills_is_one_decision_and_cannot_promote(tmp_path):
    store = store_at(tmp_path)
    p = TradeStreamProcessor(store, [LEADER])
    sweep(p, T, 50)
    assert p.decisions[LEADER.key] == 1
    for k in range(10):  # candidate buys 10 times after that single decision
        p.on_trade(tr(CAND.address, MAKER, T + 5_000 + k * 1_000))
    assert obs(store) == 1
    assert promote_candidates(store, chain=HL.value) == []


def test_three_separate_decisions_promote(tmp_path):
    store = store_at(tmp_path)
    p = TradeStreamProcessor(store, [LEADER])
    for i in range(3):
        t = T + i * 3_600_000
        sweep(p, t, 20)
        p.on_trade(tr(CAND.address, MAKER, t + 10_000))
    assert p.decisions[LEADER.key] == 3 and obs(store) == 3
    assert promote_candidates(store, chain=HL.value) == [(LEADER.key, CAND.key)]


def test_fills_within_merge_window_join_one_decision(tmp_path):
    store = store_at(tmp_path)
    p = TradeStreamProcessor(store, [LEADER])
    sweep(p, T, 5)
    sweep(p, T + DECISION_MERGE_MS, 5)          # still the same decision
    sweep(p, T + 2 * DECISION_MERGE_MS + 1, 5)  # gap > merge window -> new decision
    assert p.decisions[LEADER.key] == 2


def test_candidate_trade_counts_for_latest_decision_only(tmp_path):
    store = store_at(tmp_path)
    p = TradeStreamProcessor(store, [LEADER])
    sweep(p, T, 3)
    sweep(p, T + 60_000, 3)
    p.on_trade(tr(CAND.address, MAKER, T + 90_000))
    rows = store.db.execute("SELECT leader_ref, lag_s FROM candidate_observations "
                            "WHERE candidate_key = ?", (CAND.key,)).fetchall()
    assert len(rows) == 1 and rows[0]["lag_s"] == 30.0


def test_trades_during_the_decision_and_opposite_side_never_count(tmp_path):
    store = store_at(tmp_path)
    p = TradeStreamProcessor(store, [LEADER])
    p.on_trade(tr(LEADER.address, MAKER, T))
    p.on_trade(tr(CAND.address, MAKER, T))          # same instant
    p.on_trade(tr(LEADER.address, MAKER, T + 500))  # decision continues to T+500
    p.on_trade(tr(CAND.address, MAKER, T + 400))    # during the decision
    p.on_trade(tr(MAKER, CAND.address, T + 5_000))  # candidate SELLS: opposite side
    assert obs(store) == 0
    p.on_trade(tr(CAND.address, MAKER, T + 5_000))  # same side, after the decision
    assert obs(store) == 1


def test_lag_limit_and_decisions_per_leader_are_independent(tmp_path):
    store = store_at(tmp_path)
    p = TradeStreamProcessor(store, [LEADER, LEADER2])
    sweep(p, T, 2, leader=LEADER)
    sweep(p, T + 100_000, 2, leader=LEADER2)
    p.on_trade(tr(CAND.address, MAKER, T + 301_000))  # 301 s after LEADER, 201 s after L2
    assert obs(store, leader=LEADER) == 0
    assert obs(store, leader=LEADER2) == 1


def test_other_coin_never_matches(tmp_path):
    store = store_at(tmp_path)
    p = TradeStreamProcessor(store, [LEADER])
    sweep(p, T, 2, coin="BTC")
    p.on_trade(tr(CAND.address, MAKER, T + 5_000, coin="HYPE"))
    assert obs(store) == 0
