"""Results of the paper copy, per wallet and for a rule-bound portfolio.

Per wallet: the return of each closed paper entry, bought and sold at the
market prices read when the swaps were seen, minus ``COPY_FRICTION`` on each
side for the follower's own fees and price impact (an assumption).

Portfolio: the same entries replayed in time order under copy rules, as a
real copy would apply them. A wallet is copied only once its own closed
paper entries, before that moment, prove it copyable. Simulated only.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from statistics import median

from sqlalchemy import text

from app.memecoin import exit_lab, rug_check, strategy_lab
from app.memecoin.parse import convert, quote_value
from app.memecoin.ranking import COPY_FRICTION, KEEP, MIN_CLOSED_ENTRIES


@dataclass(frozen=True)
class CopyRules:
    stake_usd: Decimal = Decimal("10")         # paper amount per entry
    max_open: int = 10                         # positions at once
    max_daily_loss_usd: Decimal = Decimal("30")  # no new entry that UTC day
    min_closed_entries: int = MIN_CLOSED_ENTRIES
    min_avg_return: Decimal = Decimal("0")     # proven positive after costs


RULES = CopyRules()

# A paper entry is set aside as suspect, out of every result, when its entry
# price looks like a bad quote rather than the market: far below what the
# trader paid, or a copy return no realistic copy would make. Prudent: a rare
# genuine 50x is set aside too, so results can only be understated.
MIN_PLAUSIBLE_CHASE = Decimal("-0.5")
MAX_PLAUSIBLE_RETURN = Decimal("49")     # 50x


def is_suspect(entry: dict) -> bool:
    chase, result = entry.get("chase"), entry.get("raw_result")
    return bool((chase is not None and chase < MIN_PLAUSIBLE_CHASE)
                or (result and result["copy_return"] > MAX_PLAUSIBLE_RETURN))


def entry_result(entry: dict, exits: list[dict]) -> dict | None:
    """Return and closing time of a CLOSED entry; None when unpriced."""
    ratio = Decimal(0)
    for x in exits:
        if x["exit_price"] is None:
            return None
        price = convert(x["exit_price"], x["exit_unit"], entry["entry_unit"],
                        x["exit_sol_usd"])
        if price is None:
            return None
        ratio += x["fraction"] * price / entry["entry_price"]
    return {"copy_return": KEEP * KEEP * ratio - 1,
            "closed_at": max(x["detected_at"] for x in exits),
            "hold_seconds": (max(x["detected_at"] for x in exits)
                             - entry["detected_at"]).total_seconds()}


def trader_return(entry: dict, exits: list[dict]) -> Decimal | None:
    """What the trader made on the same trade: his own buy and sell prices.

    No friction: the trader's own fees are already in the amounts he paid
    and received. None when a sell is not recorded or cannot be priced.
    """
    if not entry.get("trader_price"):
        return None
    ratio = Decimal(0)
    for x in exits:
        if not x.get("t_tokens"):
            return None
        valued = quote_value(x["t_sol"], x["t_usdc"], x["t_sol_usd"])
        if valued is None:
            return None
        price = convert(valued[0] / x["t_tokens"], valued[1],
                        entry["trader_unit"], x["t_sol_usd"])
        if price is None:
            return None
        ratio += x["fraction"] * price / entry["trader_price"]
    return ratio - 1


def load(connection, owner_id: str) -> tuple[list[dict], dict]:
    entries = [dict(r) for r in connection.execute(text("""
        SELECT id, wallet_address, mint, trader_signature, trader_block_time,
               detected_at,
               detected_via, status, entry_price, entry_unit, chase,
               trader_price, trader_unit
        FROM memecoin_paper_entries WHERE owner_id = :o
        ORDER BY detected_at, id
    """), {"o": owner_id}).mappings()]
    exits: dict[int, list[dict]] = defaultdict(list)
    for r in connection.execute(text("""
        SELECT x.entry_id, x.fraction, x.detected_at, x.exit_price,
               x.exit_unit, x.exit_sol_usd,
               t.sol_amount AS t_sol, t.usdc_amount AS t_usdc,
               t.token_amount AS t_tokens, t.sol_usd AS t_sol_usd
        FROM memecoin_paper_exits x
        JOIN memecoin_paper_entries e ON e.id = x.entry_id
        LEFT JOIN memecoin_trades t
          ON t.signature = x.trader_signature
         AND t.wallet_address = e.wallet_address AND t.mint = e.mint
        WHERE e.owner_id = :o
    """), {"o": owner_id}).mappings():
        exits[r["entry_id"]].append(dict(r))
    checks = {}
    if rug_check.table_ready(connection):
        checks = {r["entry_id"]: dict(r) for r in connection.execute(text("""
            SELECT c.entry_id, c.verdict, c.reasons, c.top10_share,
                   c.checked_at
            FROM memecoin_entry_checks c
            JOIN memecoin_paper_entries e ON e.id = c.entry_id
            WHERE e.owner_id = :o
        """), {"o": owner_id}).mappings()}
    for entry in entries:
        check = checks.get(entry["id"], {})
        entry["top10_share"] = check.get("top10_share")
        entry["rug_verdict"], entry["rug_reasons"] = (
            rug_check.verdict_at_entry(
                {**check, "detected_at": entry["detected_at"]}))
        entry["raw_result"] = (entry_result(entry, exits[entry["id"]])
                               if entry["status"] == "CLOSED" else None)
        entry["suspect"] = is_suspect(entry)
        entry["result"] = None if entry["suspect"] else entry["raw_result"]
        entry["trader_return"] = (
            trader_return(entry, exits[entry["id"]])
            if entry["result"] else None)
        if entry["suspect"] and entry["status"] == "OPEN":
            entry["status"] = "SUSPECT"
    return entries, exits


def suspect_examples(entries: list[dict], limit: int = 5) -> str:
    """The suspect entries with the largest returns, for the hourly log."""
    rows = sorted((e for e in entries if e["suspect"]),
                  key=lambda e: (e["raw_result"] or {}).get(
                      "copy_return", Decimal(-1)), reverse=True)[:limit]
    return ",".join(
        f"{e['wallet_address'][:6]}:{e['mint'][:6]}:{e['trader_signature'][:8]}"
        f":chase={round(e['chase'], 3) if e['chase'] is not None else '-'}"
        f":ret={round(e['raw_result']['copy_return'], 2) if e['raw_result'] else '-'}"
        for e in rows) or "-"


def wallet_paper(entries: list[dict]) -> dict:
    closed = [e["result"] for e in entries if e["result"]]
    returns = [c["copy_return"] for c in closed]
    lags = [(e["detected_at"] - e["trader_block_time"]).total_seconds()
            for e in entries]
    chases = [e["chase"] for e in entries if e["chase"] is not None]
    count = defaultdict(int)
    for e in entries:
        count[e["status"]] += 1
    unpriced = sum(1 for e in entries if e["status"] == "CLOSED"
                   and not e["result"] and not e.get("suspect"))
    return {
        "entries": len(entries),
        "closed": len(closed),
        "open": count["OPEN"],
        "skipped_chase": count["SKIPPED_CHASE"],
        "no_price": count["NO_PRICE"] + unpriced,
        "suspect": sum(1 for e in entries if e.get("suspect")),
        "avg_copy_return": (str(round(sum(returns) / len(returns), 4))
                            if returns else None),
        "win_rate": (round(sum(1 for r in returns if r > 0) / len(returns), 4)
                     if returns else None),
        "median_detection_seconds": (round(median(lags)) if lags else None),
        "median_chase": (str(round(median(chases), 4)) if chases else None),
        "median_hold_minutes": (
            round(median(c["hold_seconds"] for c in closed) / 60, 1)
            if closed else None),
        "enough_evidence": len(closed) >= MIN_CLOSED_ENTRIES,
    }


def _eligible(history: list[tuple[datetime, Decimal]], at: datetime,
              rules: CopyRules) -> bool:
    proven = [r for closed_at, r in history if closed_at < at]
    return (len(proven) >= rules.min_closed_entries
            and sum(proven) / len(proven) > rules.min_avg_return)


def portfolio(entries: list[dict], rules: CopyRules = RULES) -> dict:
    """Replay the OPEN and CLOSED paper entries under the copy rules."""
    history: dict[str, list[tuple[datetime, Decimal]]] = defaultdict(list)
    for e in entries:
        if e["result"]:
            history[e["wallet_address"]].append(
                (e["result"]["closed_at"], e["result"]["copy_return"]))
    candidates = [e for e in entries if e["status"] in ("OPEN", "CLOSED")]
    taken: list[dict] = []
    skipped = defaultdict(int)
    loss_by_day: dict = defaultdict(Decimal)
    for e in candidates:  # in detection order
        at = e["detected_at"]
        if not _eligible(history[e["wallet_address"]], at, rules):
            skipped["not_proven"] += 1
            continue
        open_now = [t for t in taken
                    if not t["result"] or t["result"]["closed_at"] > at]
        if len(open_now) >= rules.max_open:
            skipped["max_open"] += 1
            continue
        for t in taken:  # losses realized before this moment, per UTC day
            r = t["result"]
            if r and r["closed_at"] <= at and not t.get("counted"):
                t["counted"] = True
                if r["copy_return"] < 0:
                    loss_by_day[r["closed_at"].date()] -= (
                        r["copy_return"] * rules.stake_usd)
        if loss_by_day[at.date()] >= rules.max_daily_loss_usd:
            skipped["daily_loss_cap"] += 1
            continue
        taken.append(dict(e))
    done = [t["result"] for t in taken if t["result"]]
    pnl = sum((r["copy_return"] * rules.stake_usd for r in done), Decimal(0))
    return {
        "mode": "SIMULATION",
        "rules": {"stake_usd": str(rules.stake_usd),
                  "max_open": rules.max_open,
                  "max_daily_loss_usd": str(rules.max_daily_loss_usd),
                  "min_closed_entries": rules.min_closed_entries,
                  "min_avg_return": str(rules.min_avg_return),
                  "copy_friction_per_side_assumed": str(COPY_FRICTION),
                  "exit": "with the trader, same share"},
        "entries_taken": len(taken),
        "closed": len(done),
        "open": sum(1 for t in taken if t["status"] == "OPEN"),
        "skipped": dict(skipped),
        "realized_pnl_usd": str(round(pnl, 2)),
        "win_rate": (round(sum(1 for r in done if r["copy_return"] > 0)
                           / len(done), 4) if done else None),
    }


def evidence(connection, owner_id: str) -> dict:
    """How far the paper evidence has come, for the worker's hourly log."""
    entries, exits = load(connection, owner_id)
    by_wallet: dict[str, list[dict]] = defaultdict(list)
    for entry in entries:
        by_wallet[entry["wallet_address"]].append(entry)
    reports = [wallet_paper(rows) for rows in by_wallet.values()]
    proven = [r for r in reports if r["enough_evidence"]]
    book = portfolio(entries)
    return {
        "entries": len(entries),
        "closed": sum(r["closed"] for r in reports),
        "wallets_with_entries": len(reports),
        "wallets_enough": len(proven),
        "wallets_enough_positive": sum(
            1 for r in proven if Decimal(r["avg_copy_return"]) > 0),
        "portfolio_taken": book["entries_taken"],
        "portfolio_closed": book["closed"],
        "portfolio_pnl_usd": book["realized_pnl_usd"],
        "suspect": sum(1 for e in entries if e["suspect"]),
        **strategy_lab.evidence(connection, owner_id, entries),
        **exit_lab.evidence(connection, owner_id, entries, exits),
        # entries accepted / refused / unreadable by the rug check
        "rug": "/".join(str(sum(1 for e in entries if e["rug_verdict"] == v))
                        for v in ("PASS", "BLOCK", "UNKNOWN")),
        "suspect_top": suspect_examples(entries),
    }
