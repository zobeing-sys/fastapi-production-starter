"""Decision journal: every paper decision and why, newest first. Simulated.

Nothing is stored twice: the lines are read from the paper entries, their
exits and their rug checks. A rug check never stopped a simulated buy: its
verdict is shown beside the decision.
"""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy import text

from app.memecoin import paper_report
from app.memecoin.parse import convert
from app.memecoin.ranking import KEEP
from app.memecoin.rug_check import MAX_TOP10_SHARE, REASONS

DECISION_REASONS = {
    "TRADER_BOUGHT": "un trader suivi a acheté",
    "SKIPPED_CHASE": "prix déjà trop haut par rapport au trader",
    "NO_PRICE": "aucun prix de marché lisible",
    "TRADER_SOLD": "le trader suivi a vendu",
}
MAX_LIMIT = 500


def _exit_return(entry: dict, x: dict) -> str | None:
    if entry["suspect"] or x["exit_price"] is None or not entry["entry_price"]:
        return None
    price = convert(x["exit_price"], x["exit_unit"], entry["entry_unit"],
                    x["exit_sol_usd"])
    if price is None:
        return None
    return str(round(KEEP * KEEP * price / entry["entry_price"] - 1, 4))


def _line(entry: dict, at, decision: str, reason: str, labels: dict) -> dict:
    share = entry["top10_share"] if entry["rug_verdict"] else None
    return {
        "at": at, "decision": decision, "reason": reason,
        "reason_label": DECISION_REASONS[reason],
        "mint": entry["mint"], "wallet_address": entry["wallet_address"],
        "wallet_label": labels.get(entry["wallet_address"]),
        "chase": (str(round(entry["chase"], 4))
                  if entry["chase"] is not None else None),
        "rug_check": entry["rug_verdict"] or "NOT_CHECKED",
        "rug_reasons": [REASONS.get(r, r) for r in entry["rug_reasons"]],
        "top10_share": None if share is None else str(round(share, 4)),
        "suspect_price": entry["suspect"],
    }


def journal(connection, owner_id: str, limit: int = 100) -> dict:
    entries, exits = paper_report.load(connection, owner_id)
    labels = dict(connection.execute(text("""
        SELECT wallet_address, label FROM memecoin_wallets WHERE owner_id = :o
    """), {"o": owner_id}).all())
    lines = []
    checks = {"PASS": 0, "BLOCK": 0, "UNKNOWN": 0, "NOT_CHECKED": 0}
    for e in entries:
        skipped = e["status"] in ("SKIPPED_CHASE", "NO_PRICE")
        lines.append(_line(e, e["detected_at"], "SKIP" if skipped else "BUY",
                           e["status"] if skipped else "TRADER_BOUGHT", labels))
        if not skipped:
            checks[e["rug_verdict"] or "NOT_CHECKED"] += 1
        for x in exits.get(e["id"], []):
            lines.append({**_line(e, x["detected_at"], "SELL", "TRADER_SOLD",
                                  labels),
                          "fraction": str(round(x["fraction"], 4)),
                          "copy_return": _exit_return(e, x)})
    lines.sort(key=lambda line: line["at"], reverse=True)
    return {
        "mode": "SIMULATION",
        "notice": "DECISION JOURNAL - SIMULATED - not real trades",
        "rug_check_notice": ("The rug check does not see whether liquidity is "
                             "locked: a PASS is not a proof of safety"),
        "max_top10_share": str(Decimal(MAX_TOP10_SHARE)),
        "rug_checks": checks,
        "total": len(lines),
        "decisions": lines[:min(limit, MAX_LIMIT)],
    }
