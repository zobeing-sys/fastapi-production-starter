"""Discovery worker entry point (read-only research). NOT deployed; not a Day-1 worker.

    DISCOVERY_ENABLED=true DISCOVERY_DB_PATH=/path/research.sqlite \\
        python -m discovery.worker --once [--solana] [--hl-verify] [--infer]

Defaults are off: without ``DISCOVERY_ENABLED=true`` the worker exits immediately. Each
provider also needs its own budget prerequisites (fail closed otherwise):

* Solana: ``HELIUS_RPC_URL`` and ``HELIUS_PLAN_MONTHLY_CREDITS=1000000`` (verified Free tier).
* Hyperliquid REST: ``DATABASE_URL`` for the shared rate-limit ledger and the Day-1
  ``HYPERLIQUID_INFO_MAX_WEIGHT_PER_MINUTE`` budget (the shared limiter denies otherwise).
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from datetime import UTC, datetime

from discovery.budget import BudgetDenied, HeliusCreditBudget, HyperliquidDiscoveryBudget
from discovery.clients.hyperliquid import HyperliquidDiscoveryReader, ProviderThrottled
from discovery.clients.solana_rpc import SolanaRpcReader
from discovery.core.copy_detection import CopyPolicy
from discovery.core.identity import Chain, WalletRef
from discovery.hl_discovery import ingest_fills
from discovery.inference import run_inference
from discovery.solana_discovery import (
    discover_after_leader_buy,
    ingest_wallet,
    promote_candidates,
)
from discovery.store import DiscoveryStore

LOG = logging.getLogger("fomocopy.discovery")


def solana_cycle(store: DiscoveryStore, source, *, now: datetime) -> dict:
    since = now - CopyPolicy().observation_window
    report = {"wallets": [], "windows": [], "promoted": [], "verified": []}
    for w in store.research_wallets():
        if w.chain is not Chain.SOLANA_MAINNET:
            continue
        r = ingest_wallet(source, store, w, since=since, now=now)
        report["wallets"].append({"wallet": w.key, "inserted": r.inserted,
                                  "coverage_complete": r.coverage_complete,
                                  "stopped": r.stopped_reason})
        for e in store.events_for(w.key, since):
            if e.opens_or_adds and store.window_status(e.event_id) is None:
                wr = discover_after_leader_buy(source, store, e)
                report["windows"].append({"leader_event": e.event_id, "status": wr.status,
                                          "observations": wr.observations})
    for _leader_key, cand_key in promote_candidates(store, chain=Chain.SOLANA_MAINNET.value):
        report["promoted"].append(cand_key)
    for row in store.candidate_rows():
        if row["chain"] == Chain.SOLANA_MAINNET.value and row["status"] == "PROMOTED":
            r = ingest_wallet(source, store, WalletRef.parse(row["candidate_key"]),
                              since=since, now=now)
            store.set_candidate_status(row["leader_key"], row["candidate_key"], "VERIFIED",
                                       verified_at=now.isoformat(),
                                       coverage_complete=int(r.coverage_complete))
            report["verified"].append(row["candidate_key"])
    return report


def hl_verify_cycle(store: DiscoveryStore, reader: HyperliquidDiscoveryReader, *,
                    now: datetime) -> dict:
    since = now - CopyPolicy().observation_window
    out = {"leaders": [], "verified": []}
    for leader in store.hl_leaders():
        out["leaders"].append(ingest_fills(reader, store, leader, since=since, until=now))
    promote_candidates(store, chain=Chain.HYPERCORE_MAINNET.value)
    for row in store.candidate_rows():
        if row["chain"] == Chain.HYPERCORE_MAINNET.value and row["status"] == "PROMOTED":
            res = ingest_fills(reader, store, WalletRef.parse(row["candidate_key"]),
                               since=since, until=now)
            store.set_candidate_status(row["leader_key"], row["candidate_key"], "VERIFIED",
                                       verified_at=now.isoformat(),
                                       coverage_complete=int(res["coverage_complete"]))
            out["verified"].append(res)
    return out


def _configure_shared_limiter() -> None:
    url = os.environ.get("DATABASE_URL")
    if not url:
        return  # shared limiter stays unconfigured -> every HL request is denied
    from sqlalchemy import create_engine

    from app.db.url import normalize_database_url
    from app.services.rate_limit_priority import configure_rate_limit_store

    configure_rate_limit_store(create_engine(normalize_database_url(url), pool_pre_ping=True),
                               producer="discovery_worker")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="discovery.worker")
    ap.add_argument("--once", action="store_true", required=True)
    ap.add_argument("--solana", action="store_true")
    ap.add_argument("--hl-verify", action="store_true")
    ap.add_argument("--infer", action="store_true")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO)
    if os.environ.get("DISCOVERY_ENABLED", "").lower() != "true":
        LOG.info("DISCOVERY_ENABLED is not true; exiting without doing anything")
        return 0
    path = os.environ.get("DISCOVERY_DB_PATH")
    if not path:
        LOG.error("DISCOVERY_DB_PATH is required")
        return 2
    store = DiscoveryStore(path)
    now = datetime.now(UTC)
    result: dict = {}
    try:
        if args.solana:
            result["solana"] = solana_cycle(
                store, SolanaRpcReader(HeliusCreditBudget(store)), now=now)
        if args.hl_verify:
            _configure_shared_limiter()
            result["hyperliquid"] = hl_verify_cycle(
                store, HyperliquidDiscoveryReader(HyperliquidDiscoveryBudget(store)), now=now)
        if args.infer:
            result["inference"] = run_inference(store, as_of=now)
    except (BudgetDenied, ProviderThrottled) as exc:
        LOG.warning("Discovery stopped (fail closed): %s", exc)
        result["stopped"] = str(exc)
    print(json.dumps(result, default=str, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
