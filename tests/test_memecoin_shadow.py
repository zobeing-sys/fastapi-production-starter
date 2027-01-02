"""Memecoin Shadow module: Solana swaps read, never traded."""

from __future__ import annotations

import ast
import pathlib
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.db.session import create_engine_from_settings
from app.main import create_app
from app.memecoin import ingest, ranking, solana_rpc
from app.memecoin.parse import USDC, WSOL, parse_transaction
from app.workers import trader_discovery_worker

OWNER = "memecoin-test-owner"
WALLET = "7xKXtg2CW87d97TXJSDpbD5jBkheTqA83TZRuJosgAsU"
OTHER = "9WzDXwBbmkg8ZTbNMqUxvQRAyrZzDsGYdLVL9zYtAWWM"
MINT = "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"
MINT2 = "JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN"
T0 = datetime(2026, 12, 23, 8, 0, tzinfo=UTC)


def tx(*, sol_change, tokens, fee=5000, payer=True, err=None, when=T0,
       slot=1000):
    """A jsonParsed transaction for WALLET: native lamport change and token
    balance changes {mint: (pre, post)}."""
    keys = [WALLET, OTHER] if payer else [OTHER, WALLET]
    index = keys.index(WALLET)
    pre = [10_000_000_000, 10_000_000_000]
    post = list(pre)
    post[index] += sol_change - (fee if payer else 0)
    pre_tb, post_tb = [], []
    for i, (mint, (before, after)) in enumerate(tokens.items()):
        for target, amount in ((pre_tb, before), (post_tb, after)):
            if amount is not None:
                target.append({"accountIndex": i + 2, "mint": mint,
                               "owner": WALLET,
                               "uiTokenAmount": {"uiAmountString": str(amount)}})
    return {"slot": slot, "blockTime": int(when.timestamp()),
            "meta": {"err": err, "fee": fee, "preBalances": pre,
                     "postBalances": post, "preTokenBalances": pre_tb,
                     "postTokenBalances": post_tb},
            "transaction": {"message": {"accountKeys": [
                {"pubkey": k, "signer": i == 0} for i, k in enumerate(keys)]}}}


# --- parsing ------------------------------------------------------------------


def test_buy_paid_in_native_sol_excludes_the_network_fee():
    (swap,) = parse_transaction(
        tx(sol_change=-500_000_000, tokens={MINT: (None, "1000000")}),
        WALLET, "sig1")
    assert (swap.side, swap.mint) == ("BUY", MINT)
    assert swap.token_amount == D("1000000")
    assert swap.sol_amount == D("0.5")
    assert swap.fee_sol == D("0.000005")
    assert swap.block_time == T0


def test_sell_received_in_wrapped_sol():
    (swap,) = parse_transaction(
        tx(sol_change=0, tokens={MINT: ("1000000", "0"), WSOL: ("0", "0.8")}),
        WALLET, "sig2")
    assert (swap.side, swap.sol_amount, swap.token_amount) == (
        "SELL", D("0.8"), D("1000000"))


def test_sol_to_usdc_conversion_is_not_a_memecoin_trade():
    # seen on mainnet: SOL out, USDC in, no other token
    assert parse_transaction(
        tx(sol_change=-764_475, tokens={USDC: ("0", "0.046357")}),
        WALLET, "s") == []


def test_buy_paid_in_usdc():
    (swap,) = parse_transaction(
        tx(sol_change=0, tokens={MINT: ("0", "50"), USDC: ("100", "40")}),
        WALLET, "sig3")
    assert (swap.side, swap.usdc_amount, swap.sol_amount) == (
        "BUY", D("60"), D("0"))
    assert not swap.sol_amount.is_signed()


@pytest.mark.parametrize("transaction", [
    None,
    tx(sol_change=-500_000_000, tokens={MINT: (None, "10")}, err={"x": 1}),
    # a plain token transfer: no quote moves
    tx(sol_change=0, tokens={MINT: ("10", "0")}),
    # token to token: two non-quote tokens change
    tx(sol_change=0, tokens={MINT: ("10", "0"), MINT2: ("0", "5")}),
    # an airdrop: token in, SOL in as well, nothing paid
    tx(sol_change=100_000_000, tokens={MINT: (None, "10")}),
])
def test_anything_but_a_clear_swap_gives_nothing(transaction):
    assert parse_transaction(transaction, WALLET, "s") == []


def test_wallet_not_in_the_transaction_gives_nothing():
    assert parse_transaction(tx(sol_change=-1, tokens={MINT: (None, "1")}),
                             "11111111111111111111111111111111", "s") == []


def test_fee_is_not_added_back_when_the_wallet_did_not_pay_it():
    (swap,) = parse_transaction(
        tx(sol_change=-500_000_000, tokens={MINT: (None, "10")}, payer=False),
        WALLET, "s")
    assert (swap.sol_amount, swap.fee_sol) == (D("0.5"), D("0"))


# --- ranking (pure) --------------------------------------------------------------


def row(side, tokens, sol, minutes, mint=MINT, usdc="0", px=None):
    return {"mint": mint, "side": side, "token_amount": D(tokens),
            "sol_amount": D(sol), "usdc_amount": D(usdc),
            "sol_usd": D(px) if px else None,
            "block_time": T0 + timedelta(minutes=minutes)}


def test_round_trip_return_and_assumed_copy_friction():
    report = ranking.wallet_report([
        row("BUY", "100", "1", 0), row("SELL", "100", "2", 30)])
    assert report["closed_entries"] == 1
    assert report["avg_trader_return"] == "1.0000"
    # 2 SOL * 0.98 * 0.98 / 1 SOL - 1
    assert report["avg_copy_return"] == "0.9208"
    assert report["trader_realized_pnl_sol"] == "1.000000"
    assert report["median_hold_minutes"] == 30.0
    assert report["too_fast_to_copy"] is False
    assert report["win_rate"] == 1.0


def test_sniper_holding_seconds_is_too_fast_to_copy():
    report = ranking.wallet_report([
        row("BUY", "100", "1", 0),
        {**row("SELL", "100", "1.1", 0),
         "block_time": T0 + timedelta(seconds=6)}])
    assert report["median_hold_minutes"] == 0.1
    assert report["too_fast_to_copy"] is True


def test_partial_sells_close_a_lot_only_when_all_is_sold_fifo():
    report = ranking.wallet_report([
        row("BUY", "100", "1", 0), row("BUY", "100", "2", 1),
        row("SELL", "50", "1", 2)])
    assert (report["closed_entries"], report["open_entries"]) == (0, 2)
    report = ranking.wallet_report([
        row("BUY", "100", "1", 0), row("BUY", "100", "2", 1),
        row("SELL", "150", "3", 2)])
    # first lot sold 100 at 0.02 = 2 SOL for 1 SOL
    assert (report["closed_entries"], report["open_entries"]) == (1, 1)
    assert report["avg_trader_return"] == "1.0000"


def test_sell_of_tokens_bought_before_following_is_excluded():
    report = ranking.wallet_report([row("SELL", "10", "1", 0)])
    assert report["unmatched_sells"] == 1 and report["closed_entries"] == 0


def test_usdc_round_trip_is_measured_in_usd_without_a_sol_price():
    # Fomo traders pay in USDC: no SOL price is needed for such a lot
    report = ranking.wallet_report([
        row("BUY", "10", "0", 0, usdc="100"),
        row("SELL", "10", "0", 30, usdc="150")])
    assert report["unpriced_trades"] == 0 and report["closed_entries"] == 1
    assert report["avg_trader_return"] == "0.5000"
    assert report["trader_realized_pnl_usd"] == "50.00"
    assert report["trader_realized_pnl_sol"] == "0.000000"


def test_trade_paid_in_both_assets_without_price_is_excluded_not_guessed():
    report = ranking.wallet_report([
        row("BUY", "10", "1", 0, usdc="100"),
        row("BUY", "10", "1", 1, usdc="100", px="200")])
    assert report["unpriced_trades"] == 1 and report["open_entries"] == 1


def test_sell_in_the_other_asset_needs_the_stored_sol_price():
    bought_in_sol = row("BUY", "10", "1", 0)
    report = ranking.wallet_report([
        bought_in_sol, row("SELL", "10", "0", 5, usdc="300")])
    assert report["unpriced_trades"] == 1 and report["closed_entries"] == 0
    report = ranking.wallet_report([
        bought_in_sol, row("SELL", "10", "0", 5, usdc="300", px="200")])
    # 300 USD at 200 USD/SOL = 1.5 SOL for 1 SOL
    assert report["closed_entries"] == 1
    assert report["avg_trader_return"] == "0.5000"


def test_no_trades_reports_no_invented_metric():
    report = ranking.wallet_report([])
    assert report["avg_copy_return"] is None and report["win_rate"] is None
    assert report["enough_evidence"] is False


# --- no trading code ---------------------------------------------------------------


def test_memecoin_package_cannot_sign_or_send():
    root = pathlib.Path(__file__).resolve().parents[1] / "app" / "memecoin"
    for path in root.rglob("*.py"):
        source = path.read_text()
        for banned in ("sendTransaction", "sendRawTransaction",
                       "requestAirdrop", "Keypair", "solders", "nacl",
                       "private_key", "secret_key"):
            assert banned not in source, (path, banned)
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.ImportFrom):
                assert not (node.module or "").startswith("app.execution"), path
    assert solana_rpc.READ_METHODS == {
        "getSignaturesForAddress", "getTransaction", "getAccountInfo",
        "getTokenLargestAccounts", "getMultipleAccounts"}


def test_rpc_refuses_any_other_method():
    call = solana_rpc.http_transport({"SOLANA_RPC_URL": "http://127.0.0.1:9"})
    with pytest.raises(solana_rpc.SolanaRpcError):
        call("sendTransaction", ["x"])


# --- ingestion (database) --------------------------------------------------------


class FakeRpc:
    def __init__(self, sigs, txs):
        self.sigs, self.txs, self.calls = sigs, txs, []

    def __call__(self, method, params):
        self.calls.append((method, params))
        if method == "getSignaturesForAddress":
            until = params[1].get("until")
            out = []
            for s in self.sigs:  # newest first
                if s["signature"] == until:
                    break
                out.append(s)
            return out
        return self.txs[params[0]]


@pytest.fixture
def db(migrated_postgres):
    engine = create_engine_from_settings(migrated_postgres)
    with engine.begin() as c:
        c.execute(text("TRUNCATE memecoin_entry_checks, memecoin_paper_exits,"
                       " memecoin_paper_entries,"
                       " memecoin_wallets, memecoin_trades"))
        c.execute(text("INSERT INTO memecoin_wallets (owner_id, wallet_address,"
                       " source, actor) VALUES (:o, :w, 'FOMO', 'test')"),
                  {"o": OWNER, "w": WALLET})
    yield engine
    engine.dispose()


ON = {"MEMECOIN_SHADOW_ENABLED": "true"}


def test_ingest_does_nothing_unless_enabled(db):
    assert ingest.ingest_pass(db, OWNER, now=T0, rpc=FakeRpc([], {}),
                              environ={}) is None


def test_ingest_records_swaps_once_and_moves_the_cursor(db):
    rpc = FakeRpc(
        [{"signature": "s3", "err": None}, {"signature": "s2", "err": {"x": 1}},
         {"signature": "s1", "err": None}],
        {"s1": tx(sol_change=-1_000_000_000, tokens={MINT: (None, "100")},
                  when=T0, slot=1),
         "s3": tx(sol_change=2_000_000_000, tokens={MINT: ("100", "0")},
                  when=T0 + timedelta(minutes=10), slot=3)})
    now = T0 + timedelta(minutes=12)
    pauses = []
    result = ingest.ingest_pass(db, OWNER, now=now, rpc=rpc,
                                sol_price=lambda: D("150"), environ=ON,
                                pause=pauses.append)
    assert (result.wallets, result.transactions, result.swaps) == (1, 2, 2)
    assert pauses == [ingest.RPC_PACING_SECONDS]  # between the two reads
    # the failed signature s2 is never fetched
    assert [p[0] for m, p in rpc.calls if m == "getTransaction"] == ["s1", "s3"]
    with db.connect() as c:
        trades = c.execute(text(
            "SELECT signature, side, sol_usd FROM memecoin_trades "
            "ORDER BY block_time")).all()
        cursor = c.execute(text("SELECT last_signature FROM memecoin_wallets"
                                )).scalar_one()
    # the price is kept only for the swap read within 5 minutes of it
    assert [tuple(t) for t in trades] == [("s1", "BUY", None),
                                          ("s3", "SELL", D("150"))]
    assert cursor == "s3"
    again = ingest.ingest_pass(db, OWNER, now=now, rpc=rpc, environ=ON,
                               pause=pauses.append)
    assert again.transactions == 0 and again.swaps == 0
    with db.connect() as c:
        report = ranking.ranking(c, OWNER)
    (w,) = report["wallets"]
    assert w["closed_entries"] == 1 and w["avg_trader_return"] == "1.0000"
    assert report["mode"] == "SHADOW_ONLY"


def test_one_failing_wallet_never_stops_the_others(db):
    with db.begin() as c:
        c.execute(text("INSERT INTO memecoin_wallets (owner_id, wallet_address,"
                       " source, actor) VALUES (:o, :w, 'MANUAL', 'test')"),
                  {"o": OWNER, "w": OTHER})

    def rpc(method, params):
        if params[0] == WALLET:
            raise TimeoutError("rpc down")
        return []

    result = ingest.ingest_pass(db, OWNER, now=T0, rpc=rpc, environ=ON)
    assert result.wallets == 2 and result.failed_wallets == [WALLET]
    with db.connect() as c:
        errors = dict(c.execute(text(
            "SELECT wallet_address, last_error FROM memecoin_wallets")).all())
    assert errors == {WALLET: "TimeoutError", OTHER: None}


def test_worker_tick_never_raises(db, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("x")

    monkeypatch.setattr(trader_discovery_worker, "ingest_pass", boom)
    assert trader_discovery_worker.run_memecoin_tick(db, OWNER)["result"] == \
        "TICK_FAILED"


def test_routes(migrated_postgres, db):
    app = create_app(migrated_postgres)
    token = {"X-Service-Token": migrated_postgres.backend_service_token}
    body = {"owner_id": OWNER, "wallet_address": OTHER, "source": "PUMPFUN",
            "actor": "owner", "label": "degen"}
    with TestClient(app) as client:
        assert client.post("/service/memecoin/wallets", json=body).status_code \
            == 401
        assert client.post("/service/memecoin/wallets", json=body,
                           headers=token).status_code == 201
        assert client.post("/service/memecoin/wallets", json=body,
                           headers=token).status_code == 409
        bad = {**body, "wallet_address": "0x" + "ab" * 20}
        assert client.post("/service/memecoin/wallets", json=bad,
                           headers=token).status_code == 422
        off = client.post(f"/service/memecoin/wallets/{OTHER}/state",
                          json={"owner_id": OWNER, "active": False,
                                "actor": "owner"}, headers=token)
        assert off.json() == {"wallet_address": OTHER, "active": False}
        listed = client.get(f"/service/memecoin/wallets?owner_id={OWNER}",
                            headers=token).json()["wallets"]
        assert {w["wallet_address"] for w in listed} == {WALLET, OTHER}
        report = client.get(f"/service/memecoin/ranking?owner_id={OWNER}",
                            headers=token).json()
    assert report["notice"].startswith("SOLANA MEMECOINS - OBSERVATION ONLY")
    assert len(report["wallets"]) == 2


def test_memecoin_wallets_are_read_every_five_minutes_by_default():
    interval = trader_discovery_worker.memecoin_interval_seconds({})
    assert interval == 300
    assert trader_discovery_worker.memecoin_due(None, 0.0, interval)
    assert not trader_discovery_worker.memecoin_due(100.0, 399.0, interval)
    assert trader_discovery_worker.memecoin_due(100.0, 400.0, interval)


def test_memecoin_interval_override_is_bounded_by_the_tick():
    read = trader_discovery_worker.memecoin_interval_seconds
    assert read({"MEMECOIN_INTERVAL_SECONDS": "600"}) == 600
    assert read({"MEMECOIN_INTERVAL_SECONDS": "5"}) == 60
    assert read({"MEMECOIN_INTERVAL_SECONDS": "soon"}) == 300


def _http_error(code):
    from urllib.error import HTTPError
    return HTTPError("https://rpc.invalid", code, "x", {}, None)


def test_rate_limited_rpc_call_is_tried_again(monkeypatch):
    import io
    answers = [_http_error(429), _http_error(503),
               io.BytesIO(b'{"jsonrpc":"2.0","id":1,"result":[]}')]
    pauses = []

    def fake_urlopen(request, timeout):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(solana_rpc, "urlopen", fake_urlopen)
    call = solana_rpc.http_transport({"SOLANA_RPC_URL": "https://rpc.invalid"},
                                     pause=pauses.append)
    assert call("getSignaturesForAddress", ["w", {}]) == []
    assert pauses == [1.0, 2.0]


def test_rpc_gives_up_after_the_last_retry_and_never_retries_a_refusal(
        monkeypatch):
    from urllib.error import HTTPError
    calls = []

    def always(code):
        def fake_urlopen(request, timeout):
            calls.append(code)
            raise _http_error(code)
        return fake_urlopen

    monkeypatch.setattr(solana_rpc, "urlopen", always(429))
    call = solana_rpc.http_transport({"SOLANA_RPC_URL": "https://rpc.invalid"},
                                     pause=lambda s: None)
    with pytest.raises(HTTPError):
        call("getSignaturesForAddress", ["w", {}])
    assert len(calls) == 4
    calls.clear()
    monkeypatch.setattr(solana_rpc, "urlopen", always(401))
    with pytest.raises(HTTPError):
        call("getSignaturesForAddress", ["w", {}])
    assert len(calls) == 1


def test_dormant_means_read_and_no_trade_within_seven_days():
    day = timedelta(days=1)
    assert not ingest.is_dormant(None, None, T0)  # never read: read it
    assert ingest.is_dormant(T0, None, T0)  # read, no trade at all
    assert not ingest.is_dormant(T0, T0 - 6 * day, T0)
    assert ingest.is_dormant(T0, T0 - 8 * day, T0)


def _trade(connection, wallet, when, sig):
    connection.execute(text("""
        INSERT INTO memecoin_trades (signature, wallet_address, mint, side,
            token_amount, sol_amount, usdc_amount, fee_sol, slot, block_time)
        VALUES (:s, :w, :m, 'BUY', 1, 1, 0, 0, 1, :t)
    """), {"s": sig, "w": wallet, "m": MINT, "t": when})


def test_dormant_wallet_is_read_every_six_hours_and_ranked_last(db):
    old = T0 - timedelta(days=10)
    with db.begin() as c:
        c.execute(text("INSERT INTO memecoin_wallets (owner_id, wallet_address,"
                       " source, actor) VALUES (:o, :w, 'MANUAL', 'test')"),
                  {"o": OWNER, "w": OTHER})
        c.execute(text("UPDATE memecoin_wallets SET last_read_at = :t"),
                  {"t": T0 - timedelta(hours=1)})
        _trade(c, WALLET, old, "old-trade")
        _trade(c, OTHER, T0 - timedelta(days=1), "recent-trade")
    read = []

    def rpc(method, params):
        read.append(params[0])
        return []

    result = ingest.ingest_pass(db, OWNER, now=T0, rpc=rpc, environ=ON,
                                pause=lambda s: None)
    assert result.wallets == 1 and read == [OTHER]
    read.clear()
    later = T0 + timedelta(hours=6)
    ingest.ingest_pass(db, OWNER, now=later, rpc=rpc, environ=ON,
                       pause=lambda s: None)
    assert read == [WALLET, OTHER]
    with db.connect() as c:
        report = ranking.ranking(c, OWNER, now=T0)
    assert report["dormant_after_days"] == 7
    assert [(w["wallet_address"], w["dormant"]) for w in report["wallets"]] \
        == [(OTHER, False), (WALLET, True)]
