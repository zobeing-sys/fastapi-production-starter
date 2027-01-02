"""Memecoin paper copy: realistic prices, live notices, copy rules. Simulated."""

from __future__ import annotations

import json
import threading
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D

import pytest
from sqlalchemy import text

from app.db.session import create_engine_from_settings
from app.memecoin import ingest, market, paper, paper_report, ranking, stream
from app.memecoin.market import Quote
from app.memecoin.parse import Swap
from app.workers import trader_discovery_worker as worker

OWNER = "memecoin-paper-owner"
WALLET = "7xKXtg2CW87d97TXJSDpbD5jBkheTqA83TZRuJosgAsU"
BUYER = "9WzDXwBbmkg8ZTbNMqUxvQRAyrZzDsGYdLVL9zYtAWWM"
MINT = "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"
T0 = datetime(2026, 12, 23, 8, 0, tzinfo=UTC)


def swap(side, tokens, sol, *, at=T0, sig="t1", usdc="0", wallet=WALLET):
    return Swap(signature=sig, wallet=wallet, mint=MINT, side=side,
                token_amount=D(tokens), sol_amount=D(sol), usdc_amount=D(usdc),
                fee_sol=D("0.000005"), slot=1, block_time=at)


def quote_at(price, unit="SOL", at=T0, sig="m1"):
    return lambda mint, when: Quote(D(price), unit, sig, at)


def chain_tx(payer, sol_change, tokens, *, when=T0):
    """A swap by ``payer``: lamport change and {mint: (pre, post)}."""
    keys = [payer, "11111111111111111111111111111111"]
    pre = [10_000_000_000, 0]
    post = [pre[0] + sol_change - 5000, 0]
    pre_tb, post_tb = [], []
    for mint, (before, after) in tokens.items():
        for target, amount in ((pre_tb, before), (post_tb, after)):
            if amount is not None:
                target.append({"accountIndex": 2, "mint": mint, "owner": payer,
                               "uiTokenAmount": {"uiAmountString": amount}})
    return {"slot": 5, "blockTime": int(when.timestamp()),
            "meta": {"err": None, "fee": 5000, "preBalances": pre,
                     "postBalances": post, "preTokenBalances": pre_tb,
                     "postTokenBalances": post_tb},
            "transaction": {"message": {"accountKeys": [
                {"pubkey": k, "signer": i == 0} for i, k in enumerate(keys)]}}}


class Rpc:
    def __init__(self, sigs=(), txs=None):
        self.sigs, self.txs, self.calls = list(sigs), txs or {}, []

    def __call__(self, method, params):
        self.calls.append((method, params[0]))
        if method == "getSignaturesForAddress":
            return self.sigs
        value = self.txs.get(params[0])
        return value.pop(0) if isinstance(value, list) else value


# --- market price ----------------------------------------------------------------


def test_market_price_is_the_newest_swap_known_at_that_moment():
    later = T0 + timedelta(seconds=30)
    rpc = Rpc(
        [{"signature": "after", "err": None,
          "blockTime": int((later + timedelta(seconds=5)).timestamp())},
         {"signature": "failed", "err": {"x": 1}, "blockTime": None},
         {"signature": "transfer", "err": None, "blockTime": None},
         {"signature": "buy", "err": None, "blockTime": None}],
        {"transfer": chain_tx(BUYER, 0, {MINT: ("5", "0")}),
         "buy": chain_tx(BUYER, -2_000_000_000, {MINT: (None, "1000")},
                         when=T0)})
    q = market.market_quote(rpc, MINT, later, sol_usd=None, pause=lambda s: 0)
    assert q == Quote(D("0.002"), "SOL", "buy", T0)
    read = [s for m, s in rpc.calls if m == "getTransaction"]
    assert read == ["transfer", "buy"]  # nothing after the moment, no failure


def test_no_swap_found_gives_no_price_and_reads_are_capped():
    sigs = [{"signature": f"s{i}", "err": None, "blockTime": None}
            for i in range(20)]
    rpc = Rpc(sigs, {})
    assert market.market_quote(rpc, MINT, T0, sol_usd=None,
                               pause=lambda s: 0) is None
    assert sum(m == "getTransaction" for m, _ in rpc.calls) == \
        market.MARKET_TX_READS


# --- paper entries and exits (database) ----------------------------------------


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


def entries(db):
    with db.connect() as c:
        return [dict(r) for r in c.execute(text(
            "SELECT * FROM memecoin_paper_entries ORDER BY id")).mappings()]


def follow(db, s, *, seen=T0 + timedelta(seconds=20), q=None, px=None):
    return paper.on_swap(db, OWNER, s, detected_at=seen, via="STREAM",
                         quote=q or quote_at("0.0011"), sol_usd=px)


def test_entry_is_opened_at_the_market_price_seen_not_the_traders(db):
    # trader paid 1 SOL for 1000 tokens (0.001); the market is at 0.0011
    assert follow(db, swap("BUY", "1000", "1")) == "OPEN"
    (e,) = entries(db)
    assert (e["entry_price"], e["trader_price"]) == (D("0.0011"), D("0.001"))
    assert e["chase"] == D("0.1") and e["detected_via"] == "STREAM"
    assert follow(db, swap("BUY", "1000", "1")) == "ALREADY"  # poll after
    assert len(entries(db)) == 1


def test_a_pump_already_past_the_chase_limit_is_not_followed(db):
    assert follow(db, swap("BUY", "1000", "1"), q=quote_at("0.0013")) == \
        "SKIPPED_CHASE"
    (e,) = entries(db)
    assert e["entry_price"] is None and e["chase"] == D("0.3")


def test_no_market_price_and_late_detection(db):
    assert follow(db, swap("BUY", "1000", "1"), q=lambda m, a: None) == \
        "NO_PRICE"
    old = swap("BUY", "1000", "1", sig="old")
    assert follow(db, old, seen=T0 + timedelta(minutes=16)) == "TOO_LATE"
    assert [e["status"] for e in entries(db)] == ["NO_PRICE"]


def test_usdc_trader_price_compared_with_a_sol_market_price(db):
    # trader paid 100 USD for 1000 tokens (0.1 USD); market 0.0006 SOL at 200
    assert follow(db, swap("BUY", "1000", "0", usdc="100"),
                  q=quote_at("0.0006"), px=D("200")) == "OPEN"
    assert entries(db)[0]["chase"] == D("0.2")


def test_sells_close_the_same_share_at_the_price_seen_then(db):
    follow(db, swap("BUY", "1000", "1"))
    sell = swap("SELL", "400", "1", at=T0 + timedelta(minutes=5), sig="t2")
    assert follow(db, sell, seen=T0 + timedelta(minutes=5, seconds=10),
                  q=quote_at("0.0022")) == "CLOSED"
    assert follow(db, sell, q=quote_at("0.0022")) == "NOTHING_OPEN"
    (e,) = entries(db)
    assert e["status"] == "OPEN" and e["trader_tokens_left"] == D("600")
    final = swap("SELL", "600", "1", at=T0 + timedelta(minutes=9), sig="t3")
    follow(db, final, seen=T0 + timedelta(minutes=9, seconds=10),
           q=quote_at("0.00055"))
    (e,) = entries(db)
    assert e["status"] == "CLOSED"
    with db.connect() as c:
        loaded, _ = paper_report.load(c, OWNER)
    # 0.4 x 2 + 0.6 x 0.5 = 1.1 of the entry price, then 2% on each side
    expected = D("0.98") * D("0.98") * D("1.1") - 1
    assert loaded[0]["result"]["copy_return"] == expected


def test_a_sell_of_tokens_never_followed_closes_nothing(db):
    assert follow(db, swap("SELL", "10", "1")) == "NOTHING_OPEN"


def test_an_exit_without_market_price_leaves_the_entry_unpriced(db):
    follow(db, swap("BUY", "1000", "1"))
    follow(db, swap("SELL", "1000", "2", at=T0 + timedelta(minutes=3),
                    sig="t2"), q=lambda m, a: None)
    with db.connect() as c:
        loaded, _ = paper_report.load(c, OWNER)
    report = paper_report.wallet_paper(loaded)
    assert report["closed"] == 0 and report["no_price"] == 1
    assert report["avg_copy_return"] is None


# --- copy rules, replayed -----------------------------------------------------


def closed_entry(wallet, opened, ret, *, hold=timedelta(minutes=10)):
    return {"wallet_address": wallet, "status": "CLOSED",
            "detected_at": opened, "trader_block_time": opened,
            "chase": D("0"),
            "result": {"copy_return": D(ret), "closed_at": opened + hold,
                       "hold_seconds": hold.total_seconds()}}


def test_a_wallet_is_copied_only_once_its_paper_record_proves_it():
    rows = [closed_entry(WALLET, T0 + timedelta(hours=i), "0.10")
            for i in range(12)]
    result = paper_report.portfolio(rows)
    # the first 10 build the proof; the 11th and 12th are copied
    assert result["skipped"] == {"not_proven": 10}
    assert result["entries_taken"] == 2
    assert result["realized_pnl_usd"] == "2.00"  # 2 x 10% of 10 USD
    assert result["mode"] == "SIMULATION"


def test_a_losing_record_is_never_copied():
    rows = [closed_entry(WALLET, T0 + timedelta(hours=i), "-0.05")
            for i in range(15)]
    assert paper_report.portfolio(rows)["entries_taken"] == 0


def test_daily_loss_cap_and_open_positions_cap():
    proof = [closed_entry(WALLET, T0 - timedelta(days=2, hours=i), "0.5")
             for i in range(10)]
    day = T0
    losers = [closed_entry(WALLET, day + timedelta(minutes=10 * i), "-0.9",
                           hold=timedelta(minutes=5)) for i in range(5)]
    rules = paper_report.CopyRules(max_daily_loss_usd=D("20"))
    result = paper_report.portfolio(proof + losers, rules)
    # 2 losses of 9 USD = 18 < 20, the third makes 27: the rest of the day stops
    assert result["entries_taken"] == 3
    assert result["skipped"]["daily_loss_cap"] == 2
    many = [closed_entry(WALLET, day + timedelta(seconds=i), "0.1",
                         hold=timedelta(hours=1)) for i in range(4)]
    capped = paper_report.portfolio(
        proof + many, paper_report.CopyRules(max_open=3))
    assert capped["entries_taken"] == 3 and capped["skipped"]["max_open"] == 1


# --- live notices -------------------------------------------------------------


class FakeSocket:
    def __init__(self, replies, stop):
        self.replies, self.sent, self.stop = list(replies), [], stop

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def send(self, message):
        self.sent.append(json.loads(message))

    def recv(self, timeout):
        if not self.replies:
            self.stop.set()
            raise TimeoutError
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return json.dumps(reply)


def note(sub, sig, err=None):
    return {"jsonrpc": "2.0", "method": "logsNotification",
            "params": {"subscription": sub,
                       "result": {"value": {"signature": sig, "err": err,
                                            "logs": []}}}}


def test_stream_subscribes_each_wallet_and_passes_successful_notices():
    stop = threading.Event()
    sock = FakeSocket([{"id": 1, "result": 77}, {"id": 2, "result": 78},
                       note(78, "sigB"), note(77, "bad", err={"x": 1}),
                       note(77, "sigA"), note(99, "unknown")], stop)
    seen = []
    watcher = stream.WalletStream("wss://x", lambda: [WALLET, BUYER],
                                  lambda w, s: seen.append((w, s)),
                                  connect=lambda url: sock)
    watcher.run(stop)
    assert [m["method"] for m in sock.sent] == ["logsSubscribe"] * 2
    assert {m["params"][0]["mentions"][0] for m in sock.sent} == {WALLET, BUYER}
    by_id = {m["id"]: m["params"][0]["mentions"][0] for m in sock.sent}
    assert seen == [(by_id[2], "sigB"), (by_id[1], "sigA")]


def test_stream_reconnects_after_a_failure():
    stop = threading.Event()
    attempts = []

    def connect(url):
        attempts.append(url)
        if len(attempts) == 1:
            raise ConnectionError("down")
        return FakeSocket([{"id": 1, "result": 5}], stop)

    watcher = stream.WalletStream("wss://x", lambda: [WALLET],
                                  lambda w, s: None, connect=connect)
    waits = []
    stop.wait = lambda delay: waits.append(delay)  # no real sleep
    watcher.run(stop)
    assert len(attempts) == 2 and waits == [stream.BACKOFF_SECONDS[0]]


def test_refused_subscription_is_an_error():
    with pytest.raises(stream.StreamError):
        stream.WalletStream("x", list, print).handle(
            {"id": 1, "error": {"message": "no"}}, {1: WALLET}, {})


def test_websocket_url_follows_the_rpc_url_and_keeps_its_key():
    assert stream.ws_url({"SOLANA_RPC_URL": "https://rpc.example/?api-key=k"}) \
        == "wss://rpc.example/?api-key=k"
    assert stream.ws_url({}) == "wss://api.mainnet-beta.solana.com"
    assert not stream.enabled({}) and stream.enabled(
        {"MEMECOIN_STREAM_ENABLED": "true"})


def test_each_signature_is_queued_once():
    handled = []
    q = stream.NoticeQueue(lambda w, s, at: handled.append(s), now=lambda: T0)
    for sig in ("a", "b", "a"):
        q.notice(WALLET, sig)
    stop = threading.Event()
    original = q.handle

    def handle_then_stop(w, s, at):
        original(w, s, at)
        if q.items.empty():
            stop.set()

    q.handle = handle_then_stop
    q.run(stop)
    assert handled == ["a", "b"]


def test_live_notice_is_read_recorded_and_followed(db):
    tx = chain_tx(WALLET, -1_000_000_000, {MINT: (None, "1000")}, when=T0)
    rpc = Rpc(txs={"live": [None, tx]})  # not readable at first
    followed = []
    n = ingest.read_notice(db, WALLET, "live", T0 + timedelta(seconds=3),
                           rpc=rpc, sol_usd=D("150"), pause=lambda s: 0,
                           on_swap=lambda s, at, via: followed.append(via))
    assert n == 1 and followed == ["STREAM"]
    with db.connect() as c:
        row = c.execute(text("SELECT side, sol_usd FROM memecoin_trades"
                             )).one()
    assert tuple(row) == ("BUY", D("150"))


def test_poll_follows_new_swaps_and_a_paper_failure_never_stops_it(db):
    rpc = Rpc([{"signature": "p1", "err": None}],
              {"p1": chain_tx(WALLET, -1_000_000_000, {MINT: (None, "10")})})

    def broken(s, at, via):
        raise RuntimeError("paper down")

    result = ingest.ingest_pass(db, OWNER, now=T0, rpc=rpc,
                                environ={"MEMECOIN_SHADOW_ENABLED": "true"},
                                pause=lambda s: 0, on_swap=broken)
    assert result.swaps == 1 and not result.failed_wallets


def test_ranking_reports_paper_results_and_the_rule_bound_portfolio(db):
    follow(db, swap("BUY", "1000", "1"))
    with db.connect() as c:
        report = ranking.ranking(c, OWNER)
    (w,) = report["wallets"]
    assert w["paper"]["open"] == 1 and w["paper"]["entries"] == 1
    assert w["paper"]["median_detection_seconds"] == 20
    assert report["paper_portfolio"]["mode"] == "SIMULATION"
    assert report["paper_notice"].startswith("PAPER COPY - SIMULATED")
    assert report["mode"] == "SHADOW_ONLY"


def test_hourly_evidence_line_counts_entries_and_proven_wallets(
        db, monkeypatch):
    follow(db, swap("BUY", "1000", "1"))
    monkeypatch.setenv("MEMECOIN_SHADOW_ENABLED", "true")
    lines = []
    monkeypatch.setattr(worker.LOG, "info",
                        lambda msg, *a: lines.append(msg % a))
    summary = worker.log_paper_evidence(db, OWNER)
    assert summary["entries"] == 1 and summary["wallets_with_entries"] == 1
    assert summary["closed"] == 0 and summary["wallets_enough"] == 0
    assert summary["portfolio_taken"] == 0
    assert lines[-1].startswith("Memecoin paper evidence entries=1 ")
    monkeypatch.setenv("MEMECOIN_SHADOW_ENABLED", "false")
    assert worker.log_paper_evidence(db, OWNER) is None


def test_live_wallets_skip_dormant_ones(db):
    with db.begin() as c:
        c.execute(text("UPDATE memecoin_wallets SET last_read_at = :t"),
                  {"t": T0})
    assert ingest.live_wallets(db, OWNER, T0) == []  # read, no trade
    with db.begin() as c:
        c.execute(text("UPDATE memecoin_wallets SET last_read_at = NULL"))
    assert ingest.live_wallets(db, OWNER, T0) == [WALLET]


def test_stream_starts_only_when_both_flags_are_on(monkeypatch, db):
    monkeypatch.delenv("MEMECOIN_STREAM_ENABLED", raising=False)
    monkeypatch.setenv("MEMECOIN_SHADOW_ENABLED", "true")
    assert worker.start_memecoin_stream(db, OWNER, threading.Event()) == []


def test_sol_price_is_cached_and_a_failure_gives_none():
    calls = []
    clock = [0.0]

    def read():
        calls.append(1)
        if len(calls) == 2:
            raise TimeoutError
        return D("150")

    price = worker.CachedPrice(read, ttl=60, clock=lambda: clock[0])
    assert price() == D("150") and price() == D("150") and len(calls) == 1
    clock[0] = 61
    assert price() is None


def test_stream_only_subscribes():
    source = (stream.__file__ and open(stream.__file__).read())
    assert stream.SUBSCRIBE_METHOD == "logsSubscribe"
    for banned in ("sendTransaction", "signTransaction", "Keypair"):
        assert banned not in source


POOL = "5Q544fKrFoe6tsEbD7S8EmxGTJYAKtTVhAW5Q5pge4j1"
BOT = "HN7cABqLq46Es1jh92dQQisAq662SmxELLLsHHe4YWrH"


def arbitrage_tx(when=T0):
    """A bot routes through a pool: the bot pays the fee and ends with only
    wrapped SOL; the pool gives 1000 tokens for 3 wrapped SOL."""
    def bal(owner, mint, amount):
        return {"accountIndex": 2, "mint": mint, "owner": owner,
                "uiTokenAmount": {"uiAmountString": amount}}
    wsol = "So11111111111111111111111111111111111111112"
    return {"slot": 9, "blockTime": int(when.timestamp()),
            "meta": {"err": None, "fee": 5000,
                     "preBalances": [10_000_000_000], "postBalances":
                     [10_000_000_000 - 5000],
                     "preTokenBalances": [bal(POOL, MINT, "5000"),
                                          bal(POOL, wsol, "10"),
                                          bal(BOT, MINT, "0"),
                                          bal(BOT, wsol, "4")],
                     "postTokenBalances": [bal(POOL, MINT, "4000"),
                                           bal(POOL, wsol, "13"),
                                           bal(BOT, MINT, "0"),
                                           bal(BOT, wsol, "4.01")]},
            "transaction": {"message": {"accountKeys": [
                {"pubkey": BOT, "signer": True}]}}}


def test_a_pool_trade_inside_a_bot_transaction_gives_the_market_price():
    rpc = Rpc([{"signature": "arb", "err": None, "blockTime": None}],
              {"arb": arbitrage_tx()})
    q = market.market_quote(rpc, MINT, T0, sol_usd=None, pause=lambda s: 0)
    # the pool sold 1000 tokens for 3 SOL
    assert q == Quote(D("0.003"), "SOL", "arb", T0)


def test_ranking_and_hourly_line_carry_the_strategy_lab(db, monkeypatch):
    with db.begin() as c:
        c.execute(text(
            "INSERT INTO memecoin_trades (signature, wallet_address, mint,"
            " side, token_amount, sol_amount, usdc_amount, fee_sol, slot,"
            " block_time) VALUES ('t1', :w, :m, 'BUY', 1000, 1, 0, 0, 1, :t)"),
            {"w": WALLET, "m": MINT, "t": T0})
    follow(db, swap("BUY", "1000", "1"))
    with db.connect() as c:
        report = ranking.ranking(c, OWNER)
        summary = paper_report.evidence(c, OWNER)
    first = {s["key"]: s for s in report["strategy_lab"]["strategies"]}
    assert first["FIRST_BUY"]["open"] == 1 and first["ALL"]["open"] == 1
    assert first["CLUSTER"]["entries"] == 0
    assert summary["lab_first_buy"] == "0/0.00"


def test_an_entry_far_below_the_traders_price_is_set_aside_as_suspect(db):
    # trader paid 0.001 SOL a token; the "market" quote read 0.0001 (-90 %)
    follow(db, swap("BUY", "1000", "1"), q=quote_at("0.0001"))
    with db.connect() as c:
        loaded, _ = paper_report.load(c, OWNER)
        summary = paper_report.evidence(c, OWNER)
    (e,) = loaded
    assert e["suspect"] and e["status"] == "SUSPECT" and e["result"] is None
    assert summary["suspect"] == 1 and summary["portfolio_taken"] == 0
    assert ":chase=-0.9" in summary["suspect_top"]
    assert summary["suspect_top"].endswith(":ret=-")


def test_a_return_no_realistic_copy_makes_is_suspect():
    big = {"chase": D("0"), "raw_result": {"copy_return": D("1300")}}
    fine = {"chase": D("0.1"), "raw_result": {"copy_return": D("3")}}
    assert paper_report.is_suspect(big)
    assert not paper_report.is_suspect(fine)


def test_lab_compares_the_traders_own_return_with_the_copy(db):
    # trader buys 1000 for 1 SOL (0.001), sells all for 3 SOL (0.003): +200 %
    with db.begin() as c:
        for sig, side, sol in (("t1", "BUY", 1), ("t2", "SELL", 3)):
            c.execute(text(
                "INSERT INTO memecoin_trades (signature, wallet_address, mint,"
                " side, token_amount, sol_amount, usdc_amount, fee_sol, slot,"
                " block_time) VALUES (:s, :w, :m, :side, 1000, :sol, 0, 0, 1,"
                " :t)"), {"s": sig, "w": WALLET, "m": MINT, "side": side,
                          "sol": sol, "t": T0})
    follow(db, swap("BUY", "1000", "1"))             # copy enters at 0.0011
    later = T0 + timedelta(minutes=5)
    follow(db, swap("SELL", "1000", "3", sig="t2", at=later),
           seen=later + timedelta(seconds=20), q=quote_at("0.0022"))
    with db.connect() as c:
        loaded, _ = paper_report.load(c, OWNER)
        report = ranking.ranking(c, OWNER)
        line = paper_report.evidence(c, OWNER)
    assert loaded[0]["trader_return"] == D("2")
    s = {x["key"]: x for x in report["strategy_lab"]["strategies"]}["ALL"]
    assert s["compared"] == 1 and s["trader_avg_return"] == "2.0000"
    # copy: 0.0011 -> 0.0022 minus 2 % each side = 0.9208
    assert s["copy_avg_return_same_trades"] == "0.9208"
    assert s["copy_gap"] == "-1.0792" and s["trader_win_rate"] == 1
    assert line["vs_all"] == "1/2.0000/0.9208"
