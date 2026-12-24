"""Strategy lab: copy filters compared on the same paper entries. Simulated."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal as D

from app.memecoin import strategy_lab as lab

T0 = datetime(2026, 12, 24, 9, 0, tzinfo=UTC)
A, B = "walletA", "walletB"
M1, M2 = "mint1", "mint2"


def buy(sig, wallet, mint, minutes, usdc="0", sol="1", sol_usd="100"):
    return {"signature": sig, "wallet_address": wallet, "mint": mint,
            "block_time": T0 + timedelta(minutes=minutes),
            "sol_amount": D(sol), "usdc_amount": D(usdc),
            "sol_usd": D(sol_usd)}


def entry(i, sig, wallet, mint, minutes, ret=None, chase="0.01",
          status=None):
    at = T0 + timedelta(minutes=minutes)
    return {"id": i, "trader_signature": sig, "wallet_address": wallet,
            "mint": mint, "trader_block_time": at,
            "detected_at": at + timedelta(seconds=20),
            "chase": None if chase is None else D(chase),
            "status": status or ("CLOSED" if ret is not None else "OPEN"),
            "result": None if ret is None else {"copy_return": D(ret)}}


def by_key(report):
    return {s["key"]: s for s in report["strategies"]}


def test_first_buy_keeps_only_the_first_buy_of_a_token():
    buys = [buy("a1", A, M1, 0), buy("a2", A, M1, 1), buy("a3", A, M1, 2)]
    entries = [entry(1, "a1", A, M1, 0, "0.50"),
               entry(2, "a2", A, M1, 1, "-0.20"),
               entry(3, "a3", A, M1, 2, "-0.20")]
    s = by_key(lab.lab(entries, buys))
    assert s["ALL"]["closed"] == 3 and s["ALL"]["avg_copy_return"] == "0.0333"
    assert s["FIRST_BUY"]["closed"] == 1
    assert s["FIRST_BUY"]["avg_copy_return"] == "0.5000"
    assert s["FIRST_BUY"]["pnl_usd"] == "5.00"
    # 0.15 $ each side on a 10 $ stake
    assert s["FIRST_BUY"]["avg_copy_return_after_fixed_fees"] == "0.4700"
    assert s["FIRST_BUY"]["pnl_usd_after_fixed_fees"] == "4.70"


def test_conviction_needs_a_buy_three_times_the_usual_from_earlier_buys():
    buys = [buy(f"s{i}", A, f"m{i}", i, sol="0.5") for i in range(5)]
    buys += [buy("big", A, M1, 10, sol="2"), buy("usual", A, M2, 11,
                                                 sol="0.5")]
    entries = [entry(1, "big", A, M1, 10, "0.3"),
               entry(2, "usual", A, M2, 11, "0.1"),
               entry(3, "s0", A, "m0", 0, "0.1")]  # no history yet
    tags = lab.tags(entries, buys)
    assert "CONVICTION" in tags[1]
    assert "CONVICTION" not in tags[2] and "CONVICTION" not in tags[3]


def test_cluster_needs_another_wallet_on_the_token_within_the_hour():
    buys = [buy("b1", B, M1, 0), buy("a1", A, M1, 30),
            buy("b2", B, M2, 0), buy("a2", A, M2, 90),
            buy("a3", A, "solo", 5)]
    entries = [entry(1, "a1", A, M1, 30, "0.2"),
               entry(2, "a2", A, M2, 90, "0.2"),
               entry(3, "b1", B, M1, 0, "0.2"),  # A came after: unknown then
               entry(4, "a3", A, "solo", 5, "0.2")]
    tags = lab.tags(entries, buys)
    assert "CLUSTER" in tags[1] and "FIRST_AND_CLUSTER" in tags[1]
    assert "CLUSTER" not in tags[2]  # 90 min later
    assert "CLUSTER" not in tags[3] and "CLUSTER" not in tags[4]


def test_low_chase_drops_wallets_usually_reached_too_late():
    entries = [entry(i, f"s{i}", A, f"m{i}", i, "0.1", chase="0.30")
               for i in range(1, 5)]
    entries += [entry(10 + i, f"t{i}", B, f"n{i}", i, "0.1", chase="0.02")
                for i in range(1, 5)]
    tags = lab.tags(entries, [])
    assert all("LOW_CHASE" in tags[i] for i in (1, 2, 3))  # little history
    assert "LOW_CHASE" not in tags[4]  # 3 earlier entries at 30 %
    assert "LOW_CHASE" in tags[14]


def test_skipped_and_unpriced_entries_count_apart_and_verdict_needs_30():
    entries = [entry(1, "x", A, M1, 0, status="SKIPPED_CHASE"),
               entry(2, "y", A, M2, 1, status="NO_PRICE")]
    s = by_key(lab.lab(entries, []))["ALL"]
    assert s["entries"] == 0 and s["skipped_chase"] == 1
    assert s["avg_copy_return"] is None and s["enough_evidence"] is False
    report = lab.lab(entries, [])
    assert report["mode"] == "SIMULATION"
    assert report["notice"].startswith("STRATEGY LAB - SIMULATED")
    assert [x["key"] for x in report["strategies"]] == list(lab.STRATEGIES)
