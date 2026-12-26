"""Exit lab: take-profit and stop-loss replayed on paper entries. Simulated."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal as D

from app.memecoin import exit_lab
from app.memecoin.ranking import KEEP

T0 = datetime(2026, 12, 24, 9, 0, tzinfo=UTC)


def at(m):
    return T0 + timedelta(minutes=m)


def entry(i=1, mint="m1", ret="0"):
    return {"id": i, "mint": mint, "detected_at": at(0), "entry_price": D("1"),
            "entry_unit": "USD", "result": {"copy_return": D(ret)}}


def exit_(m, price, fraction="1"):
    return {"detected_at": at(m), "fraction": D(fraction),
            "exit_price": D(price), "exit_unit": "USD", "exit_sol_usd": None}


def seen(m, price):
    return (at(m), D(price), "USD", None)


def test_take_profit_fires_at_its_level_before_the_wallet_sells():
    r, fired = exit_lab.replay(entry(), [exit_(10, "0.5")],
                               [seen(2, "1.2"), seen(5, "1.7")], D("0.5"), None)
    assert fired and r == KEEP * KEEP * D("1.5") - 1


def test_stop_loss_fills_at_the_price_seen():
    r, fired = exit_lab.replay(entry(), [exit_(10, "2")],
                               [seen(3, "0.6")], None, D("0.3"))
    assert fired and r == KEEP * KEEP * D("0.6") - 1


def test_without_a_trigger_the_wallet_exit_stands():
    r, fired = exit_lab.replay(entry(), [exit_(10, "1.2")],
                               [seen(3, "1.1"), seen(11, "3")], D("0.5"),
                               D("0.3"))
    assert not fired and r == KEEP * KEEP * D("1.2") - 1


def test_prices_before_entry_are_not_used_and_partial_sells_count():
    e = entry()
    r, fired = exit_lab.replay(e, [exit_(4, "1.1", "0.5"), exit_(10, "0.9", "0.5")],
                               [(at(-1), D("5"), "USD", None), seen(6, "2")],
                               D("0.5"), None)
    # half sold by the wallet at 1.1, the other half by the rule at 1.5
    assert fired and r == KEEP * KEEP * (D("0.55") + D("0.75")) - 1


def test_report_counts_coverage_and_rules():
    entries = [entry(1, "m1"), entry(2, "m2"), {**entry(3), "result": None}]
    exits = {1: [exit_(10, "0.5")], 2: [exit_(10, "1.1")], 3: [exit_(10, "1")]}
    prices = {"m1": [seen(5, "2")]}
    r = exit_lab.report(entries, exits, prices)
    assert r["closed"] == 2 and r["coverage"] == 1
    assert r["rules"]["TP100"]["fired"] == 1
    assert r["rules"]["SL30"]["fired"] == 0
