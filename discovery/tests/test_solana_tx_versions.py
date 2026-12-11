"""Regression: Solana transaction versions legacy / 0 / 1 (SIMD-0385) and RPC error -32015."""

import pytest

from discovery.budget import HeliusCreditBudget
from discovery.clients.solana_rpc import RpcError, SolanaRpcReader
from discovery.core.evidence import EvidenceSource
from discovery.core.identity import Chain, WalletRef
from discovery.core.solana_pump import normalize_transaction
from discovery.core.solana_tx import (
    MAX_SUPPORTED_TRANSACTION_VERSION,
    UnreadableTransaction,
    validate_transaction,
)
from discovery.solana_discovery import discover_after_leader_buy, ingest_wallet

from .core.factory import FixtureSolanaSource, at, fixture_evidence, pump_tx, sol_addr
from .helpers import HELIUS_ENV, Clock, store_at

USER = sol_addr("ver-user")
COPIER = sol_addr("ver-copier")
MINT = sol_addr("ver-mint")
EV = fixture_evidence(EvidenceSource.SOLANA_RPC_FINALIZED, "rpc", {"f": 1})


def W(a):
    return WalletRef.of(Chain.SOLANA_MAINNET, a)


def buy(label, user=USER, version="legacy", t=None, slot=1, mint=MINT):
    amount = 1_000_000
    return pump_tx(sig_label=label, slot=slot, t=t or at(days=1), user=user, mint=mint,
                   is_buy=True, token_amount=amount,
                   sol_amount=amount * 40_000_000_000 // 900_000_000_000_000,
                   pre=None, post=amount, version=version)


def sig(tx):
    return tx["transaction"]["signatures"][0]


# ------------------------------------------------------------------ pure validation/decoding
@pytest.mark.parametrize("version", ["legacy", 0, 1])
def test_supported_versions_validate_and_decode_identically(version):
    tx = buy("same", version=version)
    assert validate_transaction(tx, sig(tx)) == version
    norm = normalize_transaction(tx, EV)
    assert not norm.failed and len(norm.events) == 1
    e = norm.events[0]
    assert e.extra["consistency"] == "VERIFIED"
    assert e.source.tx_id == sig(tx) and e.source.block_ref == "slot:1"
    ref = normalize_transaction(buy("same"), EV).events[0]
    assert (e.event_id, e.size_delta, e.notional_quote) == (ref.event_id, ref.size_delta,
                                                           ref.notional_quote)


def test_v1_fixture_has_transaction_config_and_no_compute_budget_logs():
    tx = buy("v1", version=1)
    assert tx["version"] == 1 and "transactionConfig" in tx["transaction"]["message"]
    assert not any("ComputeBudget" in ln for ln in tx["meta"]["logMessages"])


@pytest.mark.parametrize("bad, reason", [
    ({"version": 2}, "unsupported_transaction_version"),
    ({"version": "1"}, "unsupported_transaction_version"),
    ({"version": True}, "unsupported_transaction_version"),
    ({"signature": "other"}, "signature_mismatch"),
    ({"meta": None}, "missing_required_fields"),
])
def test_unsupported_or_inconsistent_transactions_are_unreadable(bad, reason):
    tx = buy("bad", version=1)
    expected = sig(tx)
    if "signature" in bad:
        tx["transaction"]["signatures"] = [bad["signature"]]
    else:
        tx.update(bad)
    with pytest.raises(UnreadableTransaction) as exc:
        validate_transaction(tx, expected)
    assert exc.value.reason.startswith(reason) and exc.value.signature == expected
    with pytest.raises(UnreadableTransaction):
        validate_transaction(None, expected)


# ------------------------------------------------------------------ RPC reader
def reader(tmp_path, transport):
    budget = HeliusCreditBudget(store_at(tmp_path), environ=HELIUS_ENV, clock=Clock())
    return SolanaRpcReader(budget, environ=HELIUS_ENV, transport=transport), budget


def test_reader_requests_version_1_and_returns_v1_transactions(tmp_path):
    tx = buy("rpc-v1", version=1)
    seen = []

    def transport(url, payload):
        seen.append(payload)
        return {"result": tx}

    r, budget = reader(tmp_path, transport)
    assert MAX_SUPPORTED_TRANSACTION_VERSION == 1
    assert r.get_transaction(sig(tx)) is tx
    cfg = seen[0]["params"][1]
    assert cfg == {"commitment": "finalized", "encoding": "jsonParsed",
                   "maxSupportedTransactionVersion": 1}
    assert budget.snapshot()["used_month"] == 1  # still 1 credit


def test_rpc_32015_is_explicit_unreadable_and_still_charged(tmp_path):
    r, budget = reader(tmp_path, lambda u, p: {"error": {
        "code": -32015, "message": "Transaction version (2) is not supported"}})
    with pytest.raises(UnreadableTransaction) as exc:
        r.get_transaction("SIG")
    assert exc.value.reason == "rpc_unsupported_transaction_version"
    assert budget.snapshot()["used_month"] == 1


def test_other_rpc_errors_are_not_swallowed(tmp_path):
    r, _ = reader(tmp_path, lambda u, p: {"error": {"code": -32000}})
    with pytest.raises(RpcError):
        r.get_transaction("SIG")


def test_reader_rejects_response_for_another_signature(tmp_path):
    tx = buy("other", version=0)
    r, _ = reader(tmp_path, lambda u, p: {"result": tx})
    with pytest.raises(UnreadableTransaction, match="signature_mismatch"):
        r.get_transaction("NOT-THE-SAME")


def test_reader_none_stays_not_yet_available(tmp_path):
    r, _ = reader(tmp_path, lambda u, p: {"result": None})
    assert r.get_transaction("SIG") is None


# ------------------------------------------------------------------ discovery pipeline
def test_ingest_mixed_versions_and_unreadable_tx_is_recorded_not_fabricated(tmp_path):
    store, src = store_at(tmp_path), FixtureSolanaSource()
    t_legacy = buy("a", version="legacy", t=at(days=1), slot=1, mint=sol_addr("m1"))
    t_v0 = buy("b", version=0, t=at(days=2), slot=2, mint=sol_addr("m2"))
    t_v1 = buy("c", version=1, t=at(days=3), slot=3, mint=sol_addr("m3"))
    t_bad = buy("d", version=1, t=at(days=4), slot=4, mint=sol_addr("m4"))
    for tx in (t_legacy, t_v0, t_v1, t_bad):
        src.add_tx(USER, tx)
    src.unreadable[sig(t_bad)] = "rpc_unsupported_transaction_version"
    rep = ingest_wallet(src, store, W(USER), since=at(), fixture=True)
    assert rep.inserted == 3 and rep.unreadable_txs == 1
    assert not rep.coverage_complete  # an unreadable tx may have held a trade
    evs = store.events_for(W(USER).key)
    assert {e.source.tx_id for e in evs} == {sig(t_legacy), sig(t_v0), sig(t_v1)}
    versions = {e.source.tx_id: e.evidence.payload["transaction_version"] for e in evs}
    assert versions == {sig(t_legacy): "legacy", sig(t_v0): 0, sig(t_v1): 1}
    assert all("maxSupportedTransactionVersion=1" in e.evidence.method for e in evs)
    (row,) = store.unreadable_rows()
    assert row["signature"] == sig(t_bad) and row["slot"] == 4
    assert row["reason"] == "rpc_unsupported_transaction_version"
    assert not store.covers(f"sol:signatures|{W(USER).key}", at())
    # cursor moved past it (recorded explicitly); a rerun adds nothing and fabricates nothing
    again = ingest_wallet(src, store, W(USER), since=at(), fixture=True)
    assert again.inserted == 0 and store.event_count() == 3


def test_discovery_window_with_unreadable_tx_is_incomplete(tmp_path):
    store, src = store_at(tmp_path), FixtureSolanaSource()
    lead = buy("L", version=1, t=at(days=1), slot=10)
    follow = buy("F", user=COPIER, version=1, t=at(days=1, seconds=30), slot=11)
    src.add_everywhere(lead, USER, MINT)
    src.add_everywhere(follow, COPIER, MINT)
    ingest_wallet(src, store, W(USER), since=at(), fixture=True)
    (lev,) = store.events_for(W(USER).key)
    src.unreadable[sig(follow)] = "rpc_unsupported_transaction_version"
    wr = discover_after_leader_buy(src, store, lev, fixture=True)
    assert wr.status == "INCOMPLETE" and wr.observations == 0
    assert store.candidate_rows() == []
    assert store.unreadable_rows(f"window|{lev.event_id}")[0]["signature"] == sig(follow)


def test_discovery_window_works_on_v1_transactions(tmp_path):
    store, src = store_at(tmp_path), FixtureSolanaSource()
    src.add_everywhere(buy("L", version=1, t=at(days=1), slot=10), USER, MINT)
    src.add_everywhere(buy("F", user=COPIER, version=1, t=at(days=1, seconds=30), slot=11),
                       COPIER, MINT)
    ingest_wallet(src, store, W(USER), since=at(), fixture=True)
    (lev,) = store.events_for(W(USER).key)
    wr = discover_after_leader_buy(src, store, lev, fixture=True)
    assert wr.status == "COMPLETE" and wr.observations == 1
