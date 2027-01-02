"""Strategy lab: several ways to copy, compared on the same paper entries.

Every strategy is a filter over the paper entries already recorded (bought
and sold at the market prices read when each swap was seen). Nothing new is
read from the chain. Each filter uses only what was known when the entry was
taken, so a strategy could really have been followed live. Simulated only.

- ALL: every entry, as the paper copy does today.
- FIRST_BUY: only a wallet's first buy of a token, not the buys that follow.
- CONVICTION: only buys worth at least ``CONVICTION_MULTIPLE`` times the
  wallet's usual buy (median of its earlier buys).
- CLUSTER: only a token another followed wallet bought within the
  ``CLUSTER_WINDOW`` before.
- LOW_CHASE: only wallets that the copy did not usually reach too late:
  median price chased over their earlier entries at most ``MAX_USUAL_CHASE``.
- FIRST_AND_CLUSTER: a first buy that is also a cluster buy.
- RUG_PASS / RUG_BLOCK: tokens the rug check accepted / refused when the entry
  was taken (``app.memecoin.rug_check``). Compare the two with each other:
  entries older than the check are in neither.

Each result is also given after ``FIXED_FEE_USD`` per side on a
``STAKE_USD`` stake: network and priority fees, which weigh on small stakes.
"""

from __future__ import annotations

from bisect import bisect_left
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal
from statistics import median

from sqlalchemy import text

from app.memecoin.parse import convert, quote_value

STAKE_USD = Decimal("10")
FIXED_FEE_USD = Decimal("0.15")        # per side, network + priority fee
CONVICTION_MULTIPLE = Decimal("3")
CONVICTION_MIN_HISTORY = 5             # earlier buys needed to know "usual"
CLUSTER_WINDOW = timedelta(hours=1)
MAX_USUAL_CHASE = Decimal("0.10")
LOW_CHASE_MIN_HISTORY = 3
MIN_CLOSED_FOR_VERDICT = 30

STRATEGIES = {
    "ALL": "Tout copier (aujourd'hui)",
    "FIRST_BUY": "Seulement le premier achat d'un token",
    "CONVICTION": "Seulement les gros achats (3x la mise habituelle)",
    "CLUSTER": "Seulement si un autre trader suivi a acheté le token dans l'heure",
    "LOW_CHASE": "Seulement les traders où l'on n'arrive pas trop tard",
    "FIRST_AND_CLUSTER": "Premier achat ET un autre trader dans l'heure",
    "RUG_PASS": "Seulement les tokens acceptés par le Rug Check",
    "RUG_BLOCK": "Tokens refusés par le Rug Check (pour comparer)",
}


def load_buys(connection, owner_id: str) -> list[dict]:
    return [dict(r) for r in connection.execute(text("""
        SELECT t.signature, t.wallet_address, t.mint, t.block_time,
               t.sol_amount, t.usdc_amount, t.sol_usd
        FROM memecoin_trades t
        JOIN memecoin_wallets w ON w.wallet_address = t.wallet_address
        WHERE w.owner_id = :o AND t.side = 'BUY'
        ORDER BY t.block_time, t.signature
    """), {"o": owner_id}).mappings()]


def _usd(buy: dict) -> Decimal | None:
    value = quote_value(buy["sol_amount"], buy["usdc_amount"], buy["sol_usd"])
    if value is None:
        return None
    return convert(value[0], value[1], "USD", buy["sol_usd"])


def tags(entries: list[dict], buys: list[dict]) -> dict[int, set[str]]:
    """The strategies each entry qualifies for, from what was known then."""
    by_key = {(b["signature"], b["wallet_address"], b["mint"]): b for b in buys}
    first_buy: dict[tuple[str, str], str] = {}
    wallet_values: dict[str, list[tuple]] = defaultdict(list)
    mint_buys: dict[str, list[tuple]] = defaultdict(list)
    for b in buys:  # time order
        first_buy.setdefault((b["wallet_address"], b["mint"]), b["signature"])
        usd = _usd(b)
        if usd is not None:
            wallet_values[b["wallet_address"]].append((b["block_time"], usd))
        mint_buys[b["mint"]].append((b["block_time"], b["wallet_address"]))
    mint_times = {m: [t for t, _ in v] for m, v in mint_buys.items()}
    chases: dict[str, list[tuple]] = defaultdict(list)
    for e in entries:
        if e["chase"] is not None:
            chases[e["wallet_address"]].append((e["detected_at"], e["chase"]))
    result: dict[int, set[str]] = {}
    for e in entries:
        wallet, mint, at = e["wallet_address"], e["mint"], e["trader_block_time"]
        found = {"ALL"}
        if first_buy.get((wallet, mint)) == e["trader_signature"]:
            found.add("FIRST_BUY")
        buy = by_key.get((e["trader_signature"], wallet, mint))
        usd = _usd(buy) if buy else None
        earlier = [v for t, v in wallet_values[wallet] if t < at]
        if (usd is not None and len(earlier) >= CONVICTION_MIN_HISTORY
                and usd >= CONVICTION_MULTIPLE * median(earlier)):
            found.add("CONVICTION")
        times = mint_buys.get(mint, [])
        start = bisect_left(mint_times.get(mint, []), at - CLUSTER_WINDOW)
        if any(w != wallet and t <= at for t, w in times[start:]):
            found.add("CLUSTER")
        before = [c for t, c in chases[wallet] if t < e["detected_at"]]
        if (len(before) < LOW_CHASE_MIN_HISTORY
                or median(before) <= MAX_USUAL_CHASE):
            found.add("LOW_CHASE")
        if {"FIRST_BUY", "CLUSTER"} <= found:
            found.add("FIRST_AND_CLUSTER")
        if e.get("rug_verdict") in ("PASS", "BLOCK"):
            found.add(f"RUG_{e['rug_verdict']}")
        result[e["id"]] = found
    return result


def _summary(selected: list[dict]) -> dict:
    taken = [e for e in selected if e["status"] in ("OPEN", "CLOSED")]
    returns = [e["result"]["copy_return"] for e in taken if e["result"]]
    fee = 2 * FIXED_FEE_USD / STAKE_USD
    pairs = [(e["trader_return"], e["result"]["copy_return"]) for e in taken
             if e["result"] and e.get("trader_return") is not None]
    trader_avg = sum(t for t, _ in pairs) / len(pairs) if pairs else None
    copy_avg = sum(c for _, c in pairs) / len(pairs) if pairs else None
    pnl = sum((r * STAKE_USD for r in returns), Decimal(0))
    return {
        "entries": len(taken),
        "closed": len(returns),
        "open": sum(1 for e in taken if e["status"] == "OPEN"),
        "skipped_chase": sum(1 for e in selected
                             if e["status"] == "SKIPPED_CHASE"),
        "suspect": sum(1 for e in selected if e.get("suspect")),
        "avg_copy_return": (str(round(sum(returns) / len(returns), 4))
                            if returns else None),
        "avg_copy_return_after_fixed_fees": (
            str(round(sum(returns) / len(returns) - fee, 4))
            if returns else None),
        "win_rate": (round(sum(1 for r in returns if r > 0) / len(returns), 4)
                     if returns else None),
        "best_copy_return": str(round(max(returns), 4)) if returns else None,
        "worst_copy_return": str(round(min(returns), 4)) if returns else None,
        "pnl_usd": str(round(pnl, 2)),
        "pnl_usd_after_fixed_fees": str(round(pnl - fee * STAKE_USD
                                              * len(returns), 2)),
        "enough_evidence": len(returns) >= MIN_CLOSED_FOR_VERDICT,
        # the same closed trades, as the trader made them and as copied
        "compared": len(pairs),
        "trader_avg_return": (str(round(trader_avg, 4))
                              if pairs else None),
        "copy_avg_return_same_trades": (str(round(copy_avg, 4))
                                        if pairs else None),
        "copy_gap": (str(round(copy_avg - trader_avg, 4))
                     if pairs else None),
        "trader_win_rate": (round(sum(1 for t, _ in pairs if t > 0)
                                  / len(pairs), 4) if pairs else None),
    }


def lab(entries: list[dict], buys: list[dict]) -> dict:
    qualifies = tags(entries, buys)
    strategies = []
    for key, label in STRATEGIES.items():
        selected = [e for e in entries if key in qualifies[e["id"]]]
        strategies.append({"key": key, "label": label, **_summary(selected)})
    return {
        "mode": "SIMULATION",
        "notice": ("STRATEGY LAB - SIMULATED - the same paper entries, "
                   "filtered by what was known when each was taken"),
        "stake_usd": str(STAKE_USD),
        "fixed_fee_usd_per_side": str(FIXED_FEE_USD),
        "min_closed_for_verdict": MIN_CLOSED_FOR_VERDICT,
        "strategies": strategies,
    }


def report(connection, owner_id: str, entries: list[dict]) -> dict:
    return lab(entries, load_buys(connection, owner_id))


def evidence(connection, owner_id: str, entries: list[dict]) -> dict:
    """Per strategy for the hourly log: ``lab_<key>=closed/pnl_after_fees``
    and ``vs_<key>=compared/trader_avg/copy_avg`` on the same trades."""
    line = {}
    for s in report(connection, owner_id, entries)["strategies"]:
        key = s["key"].lower()
        line[f"lab_{key}"] = f"{s['closed']}/{s['pnl_usd_after_fixed_fees']}"
        line[f"vs_{key}"] = (f"{s['compared']}/{s['trader_avg_return']}"
                             f"/{s['copy_avg_return_same_trades']}")
    return line
