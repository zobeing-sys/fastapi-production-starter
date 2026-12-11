import pytest

from discovery.budget import DISCOVERY_WORK_CLASS, BudgetDenied, HeliusCreditBudget
from discovery.clients.hyperliquid import (
    ALLOWED_INFO_TYPES,
    FILLS_PAGE_LIMIT,
    HyperliquidDiscoveryReader,
    ProviderThrottled,
)
from discovery.clients.solana_rpc import ALLOWED_METHODS, SolanaRpcReader

from .helpers import HELIUS_ENV, Clock, FakeSharedLimiter, hl_reader, store_at

USER = "0x" + "ab" * 20


def fills(n, t0=1_000, tid0=1, step=1):
    return [{"tid": tid0 + i, "time": t0 + i * step, "coin": "BTC"} for i in range(n)]


# --------------------------------------------------------------------- Hyperliquid
def test_only_read_info_types_are_allowed(tmp_path):
    assert {"userFillsByTime", "approvedBuilders"} == ALLOWED_INFO_TYPES
    reader, lim = hl_reader(store_at(tmp_path), transport=lambda b: [])
    for t in ("order", "exchange", "recentTrades", "clearinghouseState", None):
        with pytest.raises(BudgetDenied, match="not_allowed"):
            reader.info({"type": t})
    assert lim.acquired == []


def test_request_goes_through_shared_limiter_as_discovery_p3(tmp_path):
    reader, lim = hl_reader(store_at(tmp_path), transport=lambda b: fills(50))
    reader.info({"type": "userFillsByTime", "user": USER, "startTime": 0})
    assert lim.acquired == [(DISCOVERY_WORK_CLASS, 120, "userFillsByTime")]
    assert lim.settled == [(1, 23, 50)]  # 20 + ceil(50/20) documented settle


def test_shared_limiter_denial_fails_closed_without_request(tmp_path):
    calls = []
    store = store_at(tmp_path)
    reader, _ = hl_reader(store, transport=lambda b: calls.append(b) or [],
                          limiter=FakeSharedLimiter(allow=False))
    with pytest.raises(BudgetDenied, match="shared_limiter:p3_ceiling"):
        reader.info({"type": "userFillsByTime", "user": USER, "startTime": 0})
    assert calls == []
    row = store.db.execute("SELECT units, outcome FROM provider_usage").fetchone()
    assert (row["units"], row["outcome"]) == (0, "SHARED_LIMITER_DENIED")


def test_unavailable_shared_limiter_fails_closed(tmp_path):
    calls = []
    reader, _ = hl_reader(store_at(tmp_path), transport=lambda b: calls.append(b) or [],
                          limiter=FakeSharedLimiter(raise_on_acquire=True))
    with pytest.raises(BudgetDenied, match="shared_limiter_unavailable"):
        reader.info({"type": "userFillsByTime", "user": USER, "startTime": 0})
    assert calls == []


def test_unknown_weight_fails_closed(tmp_path):
    store = store_at(tmp_path)
    budget_reader, lim = hl_reader(store, transport=lambda b: [])
    r = HyperliquidDiscoveryReader(budget_reader.budget, transport=lambda b: [],
                                   shared_limiter=lambda: lim,
                                   weight_fn=lambda b: (_ for _ in ()).throw(ValueError("x")))
    with pytest.raises(BudgetDenied, match="unknown_weight"):
        r.info({"type": "approvedBuilders", "user": USER})


def test_discovery_budget_denies_before_shared_limiter(tmp_path):
    reader, lim = hl_reader(store_at(tmp_path), transport=lambda b: [],
                            environ={"DISCOVERY_HL_MAX_WEIGHT_PER_MINUTE": "999"})
    with pytest.raises(BudgetDenied):
        reader.info({"type": "userFillsByTime", "user": USER, "startTime": 0})
    assert lim.acquired == []


def test_throttle_is_reported_to_shared_limiter(tmp_path):
    def throttled(body):
        raise ProviderThrottled(7.0)

    reader, lim = hl_reader(store_at(tmp_path), transport=throttled)
    with pytest.raises(ProviderThrottled):
        reader.info({"type": "userFillsByTime", "user": USER, "startTime": 0})
    assert lim.throttles == [7.0] and len(lim.settled) == 1


def test_fills_window_pages_with_overlap_and_dedup(tmp_path):
    pages = [fills(FILLS_PAGE_LIMIT, t0=1_000), fills(10, t0=1_000 + FILLS_PAGE_LIMIT - 1,
                                                    tid0=FILLS_PAGE_LIMIT)]
    bodies = []
    clock = Clock()

    def transport(body):
        bodies.append(body)
        clock.advance(121)
        return pages[len(bodies) - 1]

    reader, _ = hl_reader(store_at(tmp_path), transport=transport, clock=clock)
    out, complete = reader.fills_window(USER, 0, 10**12)
    assert complete
    assert len(out) == FILLS_PAGE_LIMIT + 9  # one overlapping tid deduplicated
    assert bodies[1]["startTime"] == 1_000 + FILLS_PAGE_LIMIT - 1


def test_fills_window_incomplete_when_page_budget_runs_out(tmp_path):
    clock = Clock()
    n = [0]

    def transport(body):
        clock.advance(121)
        n[0] += 1
        return fills(FILLS_PAGE_LIMIT, t0=body["startTime"] + 1, tid0=n[0] * 10_000)

    reader, _ = hl_reader(store_at(tmp_path), transport=transport, clock=clock)
    _, complete = reader.fills_window(USER, 0, 10**12, max_pages=2)
    assert not complete


# ------------------------------------------------------------------------ Solana RPC
def test_solana_reader_requires_url_and_allowlists_methods(tmp_path):
    store = store_at(tmp_path)
    budget = HeliusCreditBudget(store, environ=HELIUS_ENV)
    r = SolanaRpcReader(budget, environ={}, transport=lambda u, p: {"result": []})
    with pytest.raises(BudgetDenied, match="rpc_url_missing"):
        r.get_signatures_for_address("x", before=None, until=None, limit=10)
    r = SolanaRpcReader(budget, environ=HELIUS_ENV, transport=lambda u, p: {"result": []})
    for m in ("sendTransaction", "requestAirdrop", "simulateTransaction",
              "getTransactionsForAddress"):
        assert m not in ALLOWED_METHODS
        with pytest.raises(BudgetDenied, match="method_not_allowed"):
            r._call(m, [])


def test_solana_reader_uses_finalized_and_budget(tmp_path):
    seen = []
    store = store_at(tmp_path)
    budget = HeliusCreditBudget(store, environ=HELIUS_ENV, clock=Clock())

    def transport(url, payload):
        seen.append(payload)
        m = payload["method"]
        return {"result": {"value": None} if m == "getAccountInfo"
                else None if m == "getTransaction" else []}

    r = SolanaRpcReader(budget, environ=HELIUS_ENV, transport=transport)
    r.get_signatures_for_address("A", before="b", until="u", limit=5000)
    r.get_transaction("sig")
    r.get_account_info("acc")
    assert all(p["params"][1]["commitment"] == "finalized" for p in seen)
    assert seen[0]["params"][1]["limit"] == 1000
    assert seen[1]["params"][1]["maxSupportedTransactionVersion"] == 1
    assert budget.snapshot()["used_month"] == 3


def test_solana_rpc_429_maps_to_throttle_and_url_never_in_errors(tmp_path):
    budget = HeliusCreditBudget(store_at(tmp_path), environ=HELIUS_ENV)
    r = SolanaRpcReader(budget, environ=HELIUS_ENV,
                        transport=lambda u, p: {"error": {"code": 429, "message": "slow"}})
    with pytest.raises(ProviderThrottled):
        r.get_transaction("sig")
    r = SolanaRpcReader(budget, environ=HELIUS_ENV,
                        transport=lambda u, p: {"error": {"code": -32000}})
    with pytest.raises(RuntimeError) as exc:
        r.get_transaction("sig")
    assert "SECRET" not in str(exc.value)
