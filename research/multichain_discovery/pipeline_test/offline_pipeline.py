"""Isolated Observation -> Promotion -> Verification -> Inference harness (offline).

Two modes, both with NO network access (sockets are blocked for the whole run) and no new
blockchain collection:

* ``replay``: works on a COPY of an existing research store (for example the Codespace's
  ``/tmp/discovery-live/research.sqlite``). The original is opened read-only, copied with the
  SQLite backup API and SHA-256 hashed before and after; the run fails if it changed.
* ``synthetic``: builds a fresh store with planted, known relationships on Hyperliquid and
  Solana and checks that every stage gives the expected result (ground truth).

Stages (research only, FD-15/FD-16; nothing is user-facing, nothing triggers Follow,
monitoring, Shadow or trading):

1. Observation  - from STORED events only: leader open/add fills are grouped into DECISIONS
   (same instrument and direction, < 1 s apart). A non-leader wallet that opens/adds the same
   instrument, same direction, strictly after a decision and within the policy lag
   (HL 300 s, Solana 120 s) counts once for the latest such decision. Trades at or during
   the decision never count. Only VERIFIED-consistency events.
2. Promotion    - discovery.solana_discovery.promote_candidates (>= 3 distinct leader events).
3. Verification - offline: a promoted candidate is VERIFIED only if the store already holds its
   events; coverage is taken from the stored checkpoints. Nothing is fetched.
4. Inference    - discovery.inference.run_inference (copy-inference-0.1.0-provisional).

    python research/multichain_discovery/pipeline_test/offline_pipeline.py synthetic
    python research/multichain_discovery/pipeline_test/offline_pipeline.py replay \\
        --source /tmp/discovery-live/research.sqlite
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import socket
import sqlite3
import sys
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from discovery.core.copy_detection import CopyLabel, CopyPolicy  # noqa: E402
from discovery.core.identity import Chain, WalletRef  # noqa: E402
from discovery.inference import _stream_for, run_inference  # noqa: E402
from discovery.solana_discovery import promote_candidates  # noqa: E402
from discovery.store import DiscoveryStore  # noqa: E402

DECISION_MERGE_S = 1.0  # same as discovery.hl_discovery.DECISION_MERGE_MS
MAX_LAG_S = {Chain.HYPERCORE_MAINNET.value: 300.0, Chain.SOLANA_MAINNET.value: 120.0}  # FD-15
DEFAULT_WORKDIR = Path("/tmp/discovery-pipeline")


# ----------------------------------------------------------------------------- isolation
class NetworkBlocked(RuntimeError):
    pass


@contextlib.contextmanager
def no_network():
    """Block every outbound socket connection for the duration of the run."""
    attempts: list[str] = []
    orig_connect, orig_create = socket.socket.connect, socket.create_connection

    def deny(*args, **kwargs):
        attempts.append(repr(args[1:2])[:80])
        raise NetworkBlocked("network access is disabled in the offline pipeline")

    socket.socket.connect = deny
    socket.create_connection = deny
    try:
        yield attempts
    finally:
        socket.socket.connect = orig_connect
        socket.create_connection = orig_create


def sha256_file(path: Path) -> dict:
    out = {}
    for p in (path, Path(str(path) + "-wal"), Path(str(path) + "-journal")):
        if p.exists():
            out[p.name] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def copy_store_read_only(source: Path, dest: Path) -> None:
    if not source.is_file():
        raise FileNotFoundError(f"research store not found: {source}")
    if source.resolve() == dest.resolve():
        raise ValueError("working copy must differ from the source")
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        dest.unlink()
    src = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
    dst = sqlite3.connect(dest)
    try:
        src.backup(dst)
    finally:
        src.close()
        dst.close()


# ----------------------------------------------------------------------------- stages
def leaders(store: DiscoveryStore) -> list[WalletRef]:
    out = {w.key: w for w in store.hl_leaders()}
    out.update({w.key: w for w in store.research_wallets()})
    return list(out.values())


def stored_wallets(store: DiscoveryStore) -> list[str]:
    return [r[0] for r in store.db.execute("SELECT DISTINCT wallet_key FROM events")]


def observe(store: DiscoveryStore, *, since: datetime) -> dict:
    """Stage 1: observations from stored events only."""
    lead = leaders(store)
    lead_keys = {w.key for w in lead}
    others: dict[str, list] = {}
    for key in stored_wallets(store):
        if key in lead_keys:
            continue
        evs = [e for e in store.events_for(key, since)
               if e.opens_or_adds and e.extra.get("consistency", "VERIFIED") == "VERIFIED"]
        for e in evs:
            others.setdefault(e.instrument.key, []).append(e)
    new = skipped_same_second = 0
    per_chain: Counter = Counter()
    for w in lead:
        max_lag = MAX_LAG_S.get(w.chain.value)
        if max_lag is None:
            continue
        by_inst: dict[str, list] = {}
        for le in store.events_for(w.key, since):
            if le.opens_or_adds and le.extra.get("consistency", "VERIFIED") == "VERIFIED":
                by_inst.setdefault(le.instrument.key, []).append(le)
        for inst, les in by_inst.items():
            les.sort(key=lambda e: e.occurred_at)
            # Group leader fills into DECISIONS: same direction, < 1 s after the previous fill.
            decisions: list[list] = []
            for le in les:
                d = decisions[-1] if decisions else None
                if d and d[0].direction == le.direction and \
                        (le.occurred_at - d[-1].occurred_at).total_seconds() <= DECISION_MERGE_S:
                    d.append(le)
                else:
                    decisions.append([le])
            for ce in others.get(inst, []):
                # Attribute each candidate trade to at most ONE decision: the latest
                # same-direction leader decision that started strictly before it.
                prior = [d for d in decisions if d[0].direction == ce.direction
                         and d[0].occurred_at <= ce.occurred_at]
                if not prior:
                    continue
                d = prior[-1]
                if ce.occurred_at <= d[-1].occurred_at:
                    skipped_same_second += 1  # during / at the decision: ambiguous
                    continue
                lag = (ce.occurred_at - d[0].occurred_at).total_seconds()
                if lag <= max_lag and store.record_observation(
                        w.chain.value, w.key, ce.wallet.key, d[0].event_id, ce.event_id, lag):
                    new += 1
                    per_chain[w.chain.value] += 1
    return {"leaders": len(lead), "other_wallets_with_events": len(
        {e.wallet.key for v in others.values() for e in v}),
        "new_observations": new, "by_chain": dict(per_chain),
        "same_second_ignored": skipped_same_second}


def promote(store: DiscoveryStore) -> dict:
    out = {}
    for chain in MAX_LAG_S:
        out[chain] = [c for _, c in promote_candidates(store, chain=chain)]
    return {"promoted": out, "promoted_total": sum(len(v) for v in out.values())}


def verify(store: DiscoveryStore, *, window_start: datetime, now: datetime) -> dict:
    """Stage 3 (offline): VERIFIED only when the candidate's events are already stored."""
    verified, pending = [], []
    for row in store.candidate_rows():
        if row["status"] != "PROMOTED":
            continue
        cand = WalletRef.parse(row["candidate_key"])
        leader = WalletRef.parse(row["leader_key"])
        if not store.events_for(cand.key):
            pending.append({"candidate": cand.key,
                            "reason": "no stored events: needs collection (not done offline)"})
            continue
        complete = store.covers(_stream_for(cand), window_start) and \
            store.covers(_stream_for(leader), window_start)
        store.set_candidate_status(leader.key, cand.key, "VERIFIED", verified_at=now.isoformat(),
                                   coverage_complete=int(complete))
        verified.append({"candidate": cand.key, "leader": leader.key,
                         "coverage_complete": complete})
    return {"verified": verified, "pending_collection": pending}


def infer(store: DiscoveryStore, *, as_of: datetime) -> dict:
    res = run_inference(store, as_of=as_of)
    rows = [r for r in store.inference_rows() if r["run_id"] == res["run_id"]]
    res["pairs_detail"] = [{"leader": r["leader_key"], "follower": r["follower_key"],
                            "label": r["label"], "coverage_complete": bool(r["coverage_complete"])}
                           for r in rows]
    res["confirmed"] = sum(r["label"] == CopyLabel.CONFIRMED_BY_DIRECT_EVIDENCE.value
                           for r in rows)
    return res


def default_as_of(store: DiscoveryStore) -> datetime:
    row = store.db.execute("SELECT MAX(occurred_at) FROM events").fetchone()[0]
    if not row:
        return datetime.now(UTC)
    return datetime.fromisoformat(row) + timedelta(seconds=1)


def run_pipeline(store: DiscoveryStore, *, as_of: datetime | None = None) -> dict:
    as_of = as_of or default_as_of(store)
    window_start = as_of - CopyPolicy().observation_window
    with no_network() as attempts:
        report = {
            "as_of": as_of.isoformat(),
            "window_start": window_start.isoformat(),
            "events_in_store": store.event_count(),
            "observation": observe(store, since=window_start),
            "promotion": promote(store),
            "verification": verify(store, window_start=window_start, now=as_of),
            "inference": infer(store, as_of=as_of),
        }
    report["network_attempts_blocked"] = len(attempts)
    report["guarantees"] = {
        "no_network": len(attempts) == 0,
        "no_confirmed_labels_from_correlation": report["inference"]["confirmed"] == 0,
        "user_facing": False, "triggers_follow_monitoring_shadow_trading": False,
    }
    return report


# ----------------------------------------------------------------------------- modes
def replay(source: Path, workdir: Path, as_of: datetime | None = None) -> dict:
    before = sha256_file(source)
    work = workdir / "replay-copy.sqlite"
    copy_store_read_only(source, work)
    store = DiscoveryStore(str(work))
    try:
        report = run_pipeline(store, as_of=as_of)
    finally:
        store.close()
    after = sha256_file(source)
    report.update(mode="replay", source=str(source), working_copy=str(work),
                  source_sha256_before=before, source_sha256_after=after)
    report["guarantees"]["source_unchanged"] = before == after
    report["verdict"] = "PASS" if all(
        report["guarantees"][k] for k in ("no_network", "no_confirmed_labels_from_correlation",
                                          "source_unchanged")) else "FAIL"
    return report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("replay")
    r.add_argument("--source", required=True, type=Path)
    r.add_argument("--workdir", type=Path, default=DEFAULT_WORKDIR)
    r.add_argument("--as-of", type=datetime.fromisoformat)
    s = sub.add_parser("synthetic")
    s.add_argument("--workdir", type=Path, default=DEFAULT_WORKDIR)
    args = ap.parse_args(argv)
    if args.cmd == "replay":
        report = replay(args.source, args.workdir, args.as_of)
    else:
        from synthetic_scenario import run_synthetic

        report = run_synthetic(args.workdir)
    args.workdir.mkdir(parents=True, exist_ok=True)
    out = args.workdir / f"{args.cmd}-report.json"
    out.write_text(json.dumps(report, indent=2, default=str, sort_keys=True))
    print(json.dumps(report, indent=2, default=str, sort_keys=True))
    print(f"Report written to {out}")
    return 0 if report["verdict"] == "PASS" else 1


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    sys.exit(main())
