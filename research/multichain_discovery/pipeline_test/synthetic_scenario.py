"""Synthetic ground-truth scenario for the offline pipeline. Every wallet is SYNTHETIC."""

from __future__ import annotations

import sys
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from discovery.core.copy_detection import CopyLabel  # noqa: E402
from discovery.core.identity import Chain, WalletRef  # noqa: E402
from discovery.inference import _stream_for  # noqa: E402
from discovery.store import DiscoveryStore  # noqa: E402
from discovery.tests.core.factory import T0, evm_addr, perp_event, sol_addr  # noqa: E402
from discovery.tests.core.test_copy_detection import COINS, copy_cycles, cycle_start  # noqa: E402
from offline_pipeline import run_pipeline  # noqa: E402

AS_OF = T0 + timedelta(days=10)
HL = Chain.HYPERCORE_MAINNET
SOL = Chain.SOLANA_MAINNET


def hl(label: str) -> WalletRef:
    return WalletRef.of(HL, evm_addr("pipe-" + label))


def sol(label: str) -> WalletRef:
    return WalletRef.of(SOL, sol_addr("pipe-" + label))


W = {
    "hl_leader": hl("leader"), "hl_copier": hl("copier"), "hl_copier_gappy": hl("gappy"),
    "hl_independent": hl("independent"), "hl_same_instant": hl("same-instant"),
    "hl_front_runner": hl("front-runner"), "hl_stream_only": hl("stream-only"),
    "sol_leader": sol("leader"), "sol_copier": sol("copier"), "sol_late": sol("late"),
}

EXPECTED = {
    "hl_copier": {"status": "VERIFIED", "labels": {
        CopyLabel.COPY_RELATIONSHIP_SUSPECTED.value,
        CopyLabel.COPY_RELATIONSHIP_STRONGLY_SUPPORTED.value}},
    "hl_copier_gappy": {"status": "VERIFIED", "labels": {CopyLabel.INSUFFICIENT_DATA.value}},
    "hl_stream_only": {"status": "PROMOTED", "labels": {CopyLabel.INSUFFICIENT_DATA.value}},
    "hl_independent": {"status": None},
    "hl_same_instant": {"status": None},
    "hl_front_runner": {"status": None},
    "sol_copier": {"status": "VERIFIED", "labels": None},  # any label except CONFIRMED
    "sol_late": {"status": None},
}


def build(store: DiscoveryStore) -> None:
    since = AS_OF - timedelta(days=31)
    L, F = copy_cycles(W["hl_leader"], W["hl_copier"], 20)
    _, G = copy_cycles(W["hl_leader"], W["hl_copier_gappy"], 20, lag=lambda i: 25 + i % 7)
    opens = [e for e in L if e.opens_or_adds]
    S, R, N = [], [], []
    for i, e in enumerate(opens):
        coin = e.instrument.venue_id
        side = 1 if e.position_after > 0 else -1
        S.append(perp_event(W["hl_same_instant"], coin, e.occurred_at, 0, side))
        R.append(perp_event(W["hl_front_runner"], coin, e.occurred_at - timedelta(seconds=10),
                            0, side))
        N.append(perp_event(W["hl_independent"], COINS[(i + 1) % len(COINS)],
                            cycle_start(i) + timedelta(minutes=37), 0, -side))
    store.add_hl_leader(W["hl_leader"], "synthetic leader")
    for w, evs, complete in ((W["hl_leader"], L, True), (W["hl_copier"], F, True),
                             (W["hl_copier_gappy"], G, False), (W["hl_same_instant"], S, True),
                             (W["hl_front_runner"], R, True), (W["hl_independent"], N, True)):
        store.ingest(_stream_for(w), evs, {"synthetic": True},
                     coverage_from=since if complete else None, coverage_complete=complete)
    # A wallet seen only on the live trades stream (3 distinct leader trades), never collected.
    for i, e in enumerate(opens[:3]):
        store.record_observation(HL.value, W["hl_leader"].key, W["hl_stream_only"].key,
                                 e.event_id, f"stream:{i}", 12.0)

    # Solana: leader buys 6 mints; copier buys 30 s later; a late buyer 200 s later.
    SL, SC, SX = [], [], []
    for i in range(6):
        mint = sol_addr(f"pipe-mint-{i}")
        t = T0 + timedelta(days=1 + i, minutes=i * 13)
        SL.append(perp_event(W["sol_leader"], mint, t, 0, 1000, px=0.00004, chain=SOL))
        SC.append(perp_event(W["sol_copier"], mint, t + timedelta(seconds=30 + i), 0, 300,
                             px=0.00004, chain=SOL))
        SX.append(perp_event(W["sol_late"], mint, t + timedelta(seconds=200), 0, 500,
                             px=0.00004, chain=SOL))
    store.add_research_wallet(W["sol_leader"], "synthetic research wallet")
    for w, evs in ((W["sol_leader"], SL), (W["sol_copier"], SC), (W["sol_late"], SX)):
        store.ingest(_stream_for(w), evs, {"synthetic": True}, coverage_from=since,
                     coverage_complete=True)


def check(store: DiscoveryStore, report: dict) -> list[str]:
    failures = []
    status = {r["candidate_key"]: r["status"] for r in store.candidate_rows()}
    labels = {p["follower"]: p["label"] for p in report["inference"]["pairs_detail"]}
    for name, exp in EXPECTED.items():
        key = W[name].key
        got = status.get(key)
        if exp["status"] is None:
            if got in ("PROMOTED", "VERIFIED"):
                failures.append(f"{name}: should not be promoted, got {got}")
            continue
        if got != exp["status"]:
            failures.append(f"{name}: status {got}, expected {exp['status']}")
        lab = labels.get(key)
        if lab is None:
            failures.append(f"{name}: no inference")
        elif exp["labels"] is not None and lab not in exp["labels"]:
            failures.append(f"{name}: label {lab}, expected one of {sorted(exp['labels'])}")
        if lab == CopyLabel.CONFIRMED_BY_DIRECT_EVIDENCE.value:
            failures.append(f"{name}: correlation must never be CONFIRMED")
    if report["network_attempts_blocked"]:
        failures.append("network was attempted")
    pending = {p["candidate"] for p in report["verification"]["pending_collection"]}
    if W["hl_stream_only"].key not in pending:
        failures.append("stream-only wallet should be pending collection")
    if report["observation"]["same_second_ignored"] < 1:
        failures.append("same-instant trades were not ignored")
    return failures


def run_synthetic(workdir: Path) -> dict:
    workdir.mkdir(parents=True, exist_ok=True)
    path = workdir / "synthetic.sqlite"
    if path.exists():
        path.unlink()
    store = DiscoveryStore(str(path))
    try:
        build(store)
        report = run_pipeline(store, as_of=AS_OF)
        failures = check(store, report)
    finally:
        store.close()
    names = {w.key: n for n, w in W.items()}
    for p in report["inference"]["pairs_detail"]:
        p["follower_name"] = names.get(p["follower"])
    report.update(mode="synthetic", store=str(path), expected={
        k: {"status": v["status"], "labels": sorted(v["labels"]) if v.get("labels") else None}
        for k, v in EXPECTED.items()}, failures=failures,
        verdict="PASS" if not failures else "FAIL")
    return report
