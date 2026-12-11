"""End-to-end Solana/pump.fun discovery on a synthetic finalized ledger (no network)."""

from datetime import timedelta

import pytest

from discovery.core.identity import Chain, WalletRef
from discovery.solana_discovery import (
    discover_after_leader_buy,
    ingest_wallet,
    promote_candidates,
)
from discovery.store import MAX_ACTIVE_SOLANA_RESEARCH_WALLETS

from .core.factory import FixtureSolanaSource, at, pump_tx, sol_addr
from .helpers import store_at

LEADER = sol_addr("mvp-leader")
COPIER = sol_addr("mvp-copier")
CROWD = sol_addr("mvp-random")


def W(a):
    return WalletRef.of(Chain.SOLANA_MAINNET, a)


def buy(label, user, mint, t, slot, amount=1_000_000, pre=None, post=None, err=None):
    return pump_tx(sig_label=label, slot=slot, t=t, user=user, mint=mint, is_buy=True,
                   token_amount=amount, sol_amount=amount * 40_000_000_000 // 900_000_000_000_000,
                   pre=pre, post=amount if post is None else post, err=err)


def ledger(n_mints=3, copier_lag=30, crowd_lag=None):
    """Leader buys n mints; copier buys each mint copier_lag s later."""
    src = FixtureSolanaSource()
    slot = 100
    for i in range(n_mints):
        mint = sol_addr(f"mvp-mint-{i}")
        t = at(days=1 + i)
        src.add_everywhere(buy(f"L{i}", LEADER, mint, t, slot), LEADER, mint)
        slot += 1
        if copier_lag is not None:
            src.add_everywhere(buy(f"C{i}", COPIER, mint, t + timedelta(seconds=copier_lag),
                                   slot), COPIER, mint)
            slot += 1
        if crowd_lag is not None and i == 0:
            src.add_everywhere(buy(f"R{i}", CROWD, mint, t + timedelta(seconds=crowd_lag),
                                   slot), CROWD, mint)
            slot += 1
    return src


def test_ingest_wallet_complete_coverage_and_idempotent(tmp_path):
    store, src = store_at(tmp_path), ledger()
    rep = ingest_wallet(src, store, W(LEADER), since=at(), now=at(days=10), fixture=True)
    assert rep.inserted == 3 and rep.coverage_complete and rep.stopped_reason is None
    assert store.covers(f"sol:signatures|{W(LEADER).key}", at())
    again = ingest_wallet(src, store, W(LEADER), since=at(), now=at(days=10), fixture=True)
    assert again.inserted == 0
    assert set(src.calls) <= {"getSignaturesForAddress", "getTransaction"}
    ev = store.events_for(W(LEADER).key)
    assert all(e.evidence.source.value == "FIXTURE" for e in ev)
    a = store.attribution_for(ev[0].event_id)
    assert a["headline"] == "VERIFIED_PROTOCOL_INTERACTION"
    assert a["execution_app"] is None and not a["execution_app_verified"]


def test_unfinalized_tx_stops_without_advancing_cursor(tmp_path):
    store, src = store_at(tmp_path), ledger()
    hidden = src.by_address[LEADER][0]  # newest
    src.hidden.add(hidden)
    rep = ingest_wallet(src, store, W(LEADER), since=at(), now=at(days=10), fixture=True)
    assert rep.stopped_reason == "transaction_not_yet_finalized"
    assert not rep.coverage_complete and rep.inserted == 2
    cp = store.checkpoint(f"sol:signatures|{W(LEADER).key}")
    assert cp["cursor"]["signature"] != hidden and not cp["coverage_complete"]
    src.hidden.clear()
    rep = ingest_wallet(src, store, W(LEADER), since=at(), now=at(days=10), fixture=True)
    assert rep.inserted == 1


def test_page_budget_exhaustion_is_incomplete(tmp_path):
    store, src = store_at(tmp_path), ledger(n_mints=5, copier_lag=None)
    rep = ingest_wallet(src, store, W(LEADER), since=at(), page_limit=2, max_pages=1,
                        fixture=True)
    assert rep.stopped_reason == "page_budget_exhausted_before_window_start"
    assert not rep.coverage_complete
    assert not store.covers(f"sol:signatures|{W(LEADER).key}", at())


def test_failed_transactions_are_skipped_not_events(tmp_path):
    store, src = store_at(tmp_path), FixtureSolanaSource()
    mint = sol_addr("m-fail")
    src.add_everywhere(buy("F", LEADER, mint, at(days=1), 5, err={"InstructionError": [0, 1]}),
                       LEADER, mint)
    rep = ingest_wallet(src, store, W(LEADER), since=at(), fixture=True)
    assert rep.failed_txs == 1 and rep.inserted == 0


def test_discovery_window_records_followers_within_120s_only(tmp_path):
    store, src = store_at(tmp_path), ledger(n_mints=1, copier_lag=30, crowd_lag=121)
    ingest_wallet(src, store, W(LEADER), since=at(), fixture=True)
    (lev,) = store.events_for(W(LEADER).key)
    wr = discover_after_leader_buy(src, store, lev, fixture=True)
    assert wr.status == "COMPLETE" and wr.observations == 1
    rows = store.candidate_rows()
    assert [r["candidate_key"] for r in rows] == [W(COPIER).key]
    again = discover_after_leader_buy(src, store, lev, fixture=True)
    assert again.status == "SKIPPED"


def test_discovery_window_incomplete_when_leader_tx_unreachable(tmp_path):
    store, src = store_at(tmp_path), ledger(n_mints=1, copier_lag=30)
    ingest_wallet(src, store, W(LEADER), since=at(), fixture=True)
    (lev,) = store.events_for(W(LEADER).key)
    mint = lev.instrument.venue_id
    for k in range(5):  # newer noise so the page budget cannot reach the leader tx
        src.add_tx(mint, buy(f"N{k}", sol_addr(f"n{k}"), mint, at(days=2, seconds=k), 900 + k))
    wr = discover_after_leader_buy(src, store, lev, page_limit=2, max_pages=1, fixture=True)
    assert wr.status == "INCOMPLETE" and store.candidate_rows() == []
    assert store.window_status(lev.event_id) == "INCOMPLETE"


def test_window_too_busy_is_incomplete(tmp_path):
    store, src = store_at(tmp_path), ledger(n_mints=1, copier_lag=10, crowd_lag=20)
    ingest_wallet(src, store, W(LEADER), since=at(), fixture=True)
    (lev,) = store.events_for(W(LEADER).key)
    wr = discover_after_leader_buy(src, store, lev, max_txs=1, fixture=True)
    assert wr.status == "INCOMPLETE" and store.candidate_rows() == []


def test_promotion_needs_three_distinct_leader_buys(tmp_path):
    store, src = store_at(tmp_path), ledger(n_mints=3, copier_lag=30)
    ingest_wallet(src, store, W(LEADER), since=at(), fixture=True)
    events = store.events_for(W(LEADER).key)
    discover_after_leader_buy(src, store, events[0], fixture=True)
    discover_after_leader_buy(src, store, events[1], fixture=True)
    assert promote_candidates(store, chain=Chain.SOLANA_MAINNET.value) == []
    discover_after_leader_buy(src, store, events[2], fixture=True)
    assert promote_candidates(store, chain=Chain.SOLANA_MAINNET.value) == [
        (W(LEADER).key, W(COPIER).key)]


def test_research_wallet_cap_is_10_and_enforced_by_db(tmp_path):
    store = store_at(tmp_path)
    assert MAX_ACTIVE_SOLANA_RESEARCH_WALLETS == 10
    ws = [W(sol_addr(f"rw{i}")) for i in range(11)]
    for w in ws[:10]:
        store.add_research_wallet(w, "owner-selected research wallet")
    with pytest.raises(Exception, match="cap"):
        store.add_research_wallet(ws[10], "one too many")
    store.remove_research_wallet(ws[0])
    store.add_research_wallet(ws[10], "replaces rw0")
    with pytest.raises(Exception, match="cap"):
        store.db.execute("UPDATE research_wallets SET status='ACTIVE' WHERE wallet_key=?",
                         (ws[0].key,))
    with pytest.raises(ValueError):
        store.add_research_wallet(W(sol_addr("x")), "")


def test_ingest_is_atomic(tmp_path, monkeypatch):
    store, src = store_at(tmp_path), ledger()

    def boom(*a, **k):
        raise RuntimeError("crash mid-ingest")

    monkeypatch.setattr(store, "_put_event", boom)
    with pytest.raises(RuntimeError):
        ingest_wallet(src, store, W(LEADER), since=at(), fixture=True)
    assert store.event_count() == 0
    assert store.checkpoint(f"sol:signatures|{W(LEADER).key}") is None
