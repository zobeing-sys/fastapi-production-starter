"""Offline Observed Copy Inference runs over stored Discovery events (FD-15, research only).

Results go to the research store only. They never trigger Follow, monitoring, Watchlist,
Shadow or trading, and are not user-facing (FD-16).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from discovery.core.copy_detection import CopyPolicy, infer_copy_relationship
from discovery.core.identity import Chain, WalletRef
from discovery.store import DiscoveryStore


def _stream_for(wallet: WalletRef) -> str:
    if wallet.chain is Chain.SOLANA_MAINNET:
        return f"sol:signatures|{wallet.key}"
    return f"hl:userFillsByTime|{wallet.key}"


def run_inference(store: DiscoveryStore, *, as_of: datetime | None = None,
                  policy: CopyPolicy | None = None) -> dict:
    policy = policy or CopyPolicy()
    as_of = as_of or datetime.now(UTC)
    window_start = as_of - policy.observation_window
    run_id = "run_" + uuid.uuid4().hex[:16]
    rows = [r for r in store.candidate_rows() if r["status"] in ("PROMOTED", "VERIFIED")]
    by_leader: dict[str, list[str]] = {}
    for r in rows:
        by_leader.setdefault(r["leader_key"], []).append(r["candidate_key"])
    labels: dict[str, int] = {}
    for leader_key, cands in by_leader.items():
        leader = WalletRef.parse(leader_key)
        lev = store.events_for(leader_key, window_start)
        population = {c: store.events_for(c, window_start) for c in cands}
        for cand_key in cands:
            follower = WalletRef.parse(cand_key)
            covered = store.covers(_stream_for(leader), window_start) and \
                store.covers(_stream_for(follower), window_start)
            pop = {k: v for k, v in population.items() if k != cand_key}
            inf = infer_copy_relationship(
                leader, follower, lev, population[cand_key], coverage_complete=covered,
                policy=policy, population_events=pop if pop else None, as_of=as_of,
            )
            store.save_inference(run_id, inf, covered)
            labels[inf.label.value] = labels.get(inf.label.value, 0) + 1
    return {"run_id": run_id, "pairs": sum(labels.values()), "labels": labels,
            "policy_version": policy.version, "window_start": window_start.isoformat(),
            "window_end": as_of.isoformat()}
