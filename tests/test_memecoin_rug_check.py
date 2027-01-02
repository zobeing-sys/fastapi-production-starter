"""Rug check and decision journal. Simulated, read-only."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal as D

import pytest
from sqlalchemy import text

from app.db.session import create_engine_from_settings
from app.memecoin import journal, paper, paper_report, ranking, rug_check
from app.memecoin.market import Quote
from app.memecoin.parse import Swap
from app.workers import trader_discovery_worker as worker

OWNER = "memecoin-rug-owner"
WALLET = "7xKXtg2CW87d97TXJSDpbD5jBkheTqA83TZRuJosgAsU"
PERSON = "9WzDXwBbmkg8ZTbNMqUxvQRAyrZzDsGYdLVL9zYtAWWM"
RAYDIUM_POOL_AUTHORITY = "5Q544fKrFoe6tsEbD7S8EmxGTJYAKtTVhAW5Q5pge4j1"
MINT = "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"
T0 = datetime(2027, 1, 2, 8, 0, tzinfo=UTC)


class Rpc:
    """A token of 1000 units: ``holders`` is [(owner, amount)]."""

    def __init__(self, holders=((PERSON, 100),), mint=None, freeze=None,
                 extensions=None, holders_error=None, program="spl-token"):
        self.holders, self.error, self.calls = holders, holders_error, []
        info = {"supply": "1000", "decimals": 0, "mintAuthority": mint,
                "freezeAuthority": freeze, "isInitialized": True}
        if extensions:
            info["extensions"] = extensions
        self.account = {"data": {"program": program, "parsed": {
            "type": "mint", "info": info}}}

    def __call__(self, method, params):
        self.calls.append(method)
        if method == "getAccountInfo":
            return {"value": self.account}
        if method == "getTokenLargestAccounts":
            if self.error:
                raise self.error
            return {"value": [{"address": f"a{i}", "amount": str(n)}
                              for i, (_, n) in enumerate(self.holders)]}
        assert method == "getMultipleAccounts"
        return {"value": [{"data": {"parsed": {"info": {"owner": o}}}}
                          for o, _ in self.holders]}


def check(**kw):
    return rug_check.check_token(Rpc(**kw), MINT, T0)


def test_program_addresses_are_told_from_wallets():
    assert rug_check.is_program_address(RAYDIUM_POOL_AUTHORITY)
    assert not rug_check.is_program_address(PERSON)
    assert not rug_check.is_program_address(WALLET)


def test_a_clean_token_passes_and_the_pool_is_not_a_holder():
    c = check(holders=[(RAYDIUM_POOL_AUTHORITY, 800), (PERSON, 100)])
    assert (c.verdict, c.reasons, c.top10_share) == ("PASS", (), D("0.1"))


def test_open_authorities_and_concentration_block():
    c = check(mint=PERSON, freeze=PERSON, holders=[(PERSON, 200),
                                                   (WALLET, 101)])
    assert c.verdict == "BLOCK" and c.top10_share == D("0.301")
    assert c.reasons == ("MINT_OPEN", "FREEZE_OPEN", "TOP10_CONCENTRATED")
    assert check(holders=[(PERSON, 200), (WALLET, 100)]).verdict == "PASS"


@pytest.mark.parametrize("extension,state", [
    ("permanentDelegate", {"delegate": PERSON}),
    ("nonTransferable", {}),
    ("transferHook", {"programId": PERSON}),
    ("defaultAccountState", {"accountState": "frozen"}),
    ("pausableConfig", {"authority": PERSON}),
    ("transferFeeConfig", {"newerTransferFee": {
        "transferFeeBasisPoints": 500}}),
])
def test_token_2022_rules_that_can_trap_a_buyer_block(extension, state):
    c = check(program="spl-token-2022", extensions=[
        {"extension": extension, "state": state}])
    assert c.reasons == ("TRANSFER_RESTRICTED",)


def test_harmless_token_2022_extensions_pass():
    assert check(program="spl-token-2022", extensions=[
        {"extension": "metadataPointer", "state": {"authority": PERSON}},
        {"extension": "tokenMetadata", "state": {"name": "x"}}],
    ).verdict == "PASS"


def test_what_cannot_be_read_is_unknown_never_a_pass():
    assert check(holders_error=TimeoutError()).verdict == "UNKNOWN"
    assert check(holders=[]).verdict == "UNKNOWN"
    assert check(mint=PERSON, holders_error=TimeoutError()).verdict == "BLOCK"
    assert rug_check.check_token(lambda m, p: {"value": None}, MINT,
                                 T0).reasons == ("CHECK_FAILED",)


def test_a_check_made_too_late_is_ignored():
    row = {"verdict": "PASS", "reasons": "", "detected_at": T0}
    assert rug_check.verdict_at_entry(
        {**row, "checked_at": T0 + timedelta(minutes=5)}) == ("PASS", [])
    assert rug_check.verdict_at_entry(
        {**row, "checked_at": T0 + timedelta(minutes=6)}) == (None, [])
    assert rug_check.verdict_at_entry({"detected_at": T0}) == (None, [])


@pytest.fixture
def db(migrated_postgres):
    engine = create_engine_from_settings(migrated_postgres)
    with engine.begin() as c:
        c.execute(text("TRUNCATE memecoin_entry_checks, memecoin_paper_exits,"
                       " memecoin_paper_entries, memecoin_wallets,"
                       " memecoin_trades"))
        c.execute(text("INSERT INTO memecoin_wallets (owner_id, wallet_address,"
                       " source, actor, label) VALUES (:o, :w, 'FOMO', 'test',"
                       " 'Gake')"), {"o": OWNER, "w": WALLET})
    yield engine
    engine.dispose()


def swap(side, sig, minutes=0, tokens="1000", sol="1"):
    return Swap(signature=sig, wallet=WALLET, mint=MINT, side=side,
                token_amount=D(tokens), sol_amount=D(sol), usdc_amount=D(0),
                fee_sol=D(0), slot=1,
                block_time=T0 + timedelta(minutes=minutes))


def follow(db, s, price):
    return paper.on_swap(db, OWNER, s, via="STREAM",
                         detected_at=s.block_time + timedelta(seconds=20),
                         quote=lambda m, t: Quote(D(price), "SOL", "q", t),
                         sol_usd=None)


def checker(db, rpc, at=T0 + timedelta(seconds=30)):
    return rug_check.RugChecker(db, OWNER, rpc, now=lambda: at,
                                clock=lambda: 0)


def test_verdicts_feed_the_lab_and_the_journal(db):
    follow(db, swap("BUY", "b1"), "0.001")
    follow(db, swap("BUY", "b2", 1), "0.002")       # +100 %: not chased
    follow(db, swap("SELL", "s1", 2), "0.002")
    c = checker(db, Rpc(mint=PERSON))
    c.handle(WALLET, "b1", MINT)
    c.handle(WALLET, "b1", MINT)                    # once only
    with db.connect() as conn:
        lab = {s["key"]: s for s in
               ranking.ranking(conn, OWNER)["strategy_lab"]["strategies"]}
        line = paper_report.evidence(conn, OWNER)
        book = journal.journal(conn, OWNER)
        short = journal.journal(conn, OWNER, 1)
    assert lab["RUG_BLOCK"]["closed"] == 1 and lab["RUG_PASS"]["closed"] == 0
    assert line["lab_rug_block"].startswith("1/")
    assert line["rug"] == "0/1/0"
    assert book["mode"] == "SIMULATION" and book["total"] == 3
    assert book["rug_checks"]["BLOCK"] == 1
    sell, skip, buy = book["decisions"]
    assert [sell["decision"], skip["decision"], buy["decision"]] == [
        "SELL", "SKIP", "BUY"]
    assert sell["copy_return"] == "0.9208" and skip["reason"] == "SKIPPED_CHASE"
    assert buy["rug_check"] == "BLOCK" and buy["wallet_label"] == "Gake"
    assert buy["rug_reasons"] == [rug_check.REASONS["MINT_OPEN"]]
    assert skip["rug_check"] == "NOT_CHECKED"
    assert short["decisions"] == [sell] and short["total"] == 3


def test_a_token_is_read_once_but_a_failure_is_tried_again(db):
    rpc = Rpc()
    c = checker(db, rpc)
    assert c.check(MINT) is c.check(MINT)
    assert rpc.calls.count("getAccountInfo") == 1
    failing = Rpc(holders_error=TimeoutError())
    c = checker(db, failing)
    c.check(MINT), c.check(MINT)
    assert failing.calls.count("getAccountInfo") == 2


def test_reports_work_before_the_migration(db, monkeypatch):
    follow(db, swap("BUY", "b1"), "0.001")
    monkeypatch.setattr(rug_check, "TABLE", "not_there_yet")
    with db.connect() as conn:
        (buy,) = journal.journal(conn, OWNER)["decisions"]
    assert buy["rug_check"] == "NOT_CHECKED"


def test_only_opened_entries_are_checked(db, monkeypatch):
    sent = []

    class Checker:
        def submit(self, *a):
            sent.append(a)

    prices = iter(["0.001", "0.002"])
    monkeypatch.setattr(worker, "market_quote", lambda rpc, m, at, sol_usd:
                        Quote(D(next(prices)), "SOL", "q", at))
    hook = worker.paper_hook(db, OWNER, None, lambda: None, Checker())
    hook(swap("BUY", "b1"), T0, "STREAM")
    hook(swap("BUY", "b1"), T0, "POLL")             # already seen
    hook(swap("BUY", "b2"), T0, "STREAM")           # skipped
    assert sent == [(WALLET, "b1", MINT)]


def test_a_full_queue_drops_the_check_not_the_copy(db, monkeypatch):
    monkeypatch.setattr(rug_check, "QUEUE_SIZE", 1)
    c = checker(db, Rpc())
    c.submit("w", "a", "m")
    c.submit("w", "b", "m")
    assert c.items.qsize() == 1


def test_it_can_be_switched_off():
    assert rug_check.enabled({})
    assert not rug_check.enabled({rug_check.FLAG_ENV: "false"})


def test_journal_route_needs_the_service_token(db):
    from fastapi.testclient import TestClient

    from app.main import create_app
    with TestClient(create_app()) as client:
        r = client.get("/service/memecoin/journal", params={"owner_id": OWNER})
    assert r.status_code in (401, 403)
