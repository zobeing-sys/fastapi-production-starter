"""Tests for the offline Observation -> Promotion -> Verification -> Inference harness."""

import socket
import sqlite3
import sys
from datetime import timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import offline_pipeline as op  # noqa: E402
import synthetic_scenario as sc  # noqa: E402
from discovery.store import DiscoveryStore  # noqa: E402
from discovery.tests.core.factory import T0, perp_event  # noqa: E402


def test_synthetic_scenario_meets_ground_truth(tmp_path):
    report = sc.run_synthetic(tmp_path)
    assert report["verdict"] == "PASS", report["failures"]
    assert report["guarantees"]["no_network"]
    assert report["inference"]["confirmed"] == 0
    names = {p["follower_name"]: p["label"] for p in report["inference"]["pairs_detail"]}
    assert set(names) == {"hl_copier", "hl_copier_gappy", "hl_stream_only", "sol_copier"}


def test_network_is_blocked_inside_the_pipeline():
    with op.no_network() as attempts:
        with pytest.raises(op.NetworkBlocked):
            socket.create_connection(("api.hyperliquid.xyz", 443))
        s = socket.socket()
        with pytest.raises(op.NetworkBlocked):
            s.connect(("127.0.0.1", 9))
        s.close()
    assert len(attempts) == 2
    assert socket.create_connection is not None and socket.socket.connect is not op.NetworkBlocked


def build_source(path: Path) -> None:
    store = DiscoveryStore(str(path))
    sc.build(store)
    store.close()


def table_counts(path: Path) -> dict:
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        return {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                for t in ("events", "candidate_observations", "candidates", "inferences")}
    finally:
        con.close()


def test_replay_never_modifies_the_source_store(tmp_path):
    src = tmp_path / "research.sqlite"
    build_source(src)
    before_counts = table_counts(src)
    report = op.replay(src, tmp_path / "work", as_of=sc.AS_OF)
    assert report["verdict"] == "PASS"
    assert report["source_sha256_before"] == report["source_sha256_after"]
    assert table_counts(src) == before_counts  # evidence preserved
    work = table_counts(Path(report["working_copy"]))
    assert work["events"] == before_counts["events"]
    assert work["inferences"] > 0 and work["candidate_observations"] > before_counts[
        "candidate_observations"]


def test_replay_refuses_missing_source_and_same_path(tmp_path):
    with pytest.raises(FileNotFoundError):
        op.replay(tmp_path / "nope.sqlite", tmp_path / "w")
    src = tmp_path / "w" / "replay-copy.sqlite"
    src.parent.mkdir()
    build_source(src)
    with pytest.raises(ValueError):
        op.replay(src, tmp_path / "w")


def test_replay_is_deterministic_on_the_same_data(tmp_path):
    src = tmp_path / "research.sqlite"
    build_source(src)
    a = op.replay(src, tmp_path / "a", as_of=sc.AS_OF)
    b = op.replay(src, tmp_path / "b", as_of=sc.AS_OF)
    strip = lambda r: sorted((p["leader"], p["follower"], p["label"])  # noqa: E731
                             for p in r["inference"]["pairs_detail"])
    assert strip(a) == strip(b)
    assert a["observation"]["new_observations"] == b["observation"]["new_observations"]


def test_default_as_of_is_one_second_after_latest_event(tmp_path):
    src = tmp_path / "research.sqlite"
    build_source(src)
    store = DiscoveryStore(str(src))
    latest = store.db.execute("SELECT MAX(occurred_at) FROM events").fetchone()[0]
    assert op.default_as_of(store).isoformat() > latest
    store.close()


def test_observation_rules(tmp_path):
    store = DiscoveryStore(str(tmp_path / "s.sqlite"))
    lead, other = sc.hl("rule-leader"), sc.hl("rule-other")
    store.add_hl_leader(lead, "test")
    t = T0
    L = [perp_event(lead, "BTC", t, 0, 1), perp_event(lead, "BTC", t + timedelta(seconds=60), 1, 2)]
    others_evs = [
        perp_event(other, "BTC", t + timedelta(seconds=90), 0, 1),       # 30 s after 2nd leader
        perp_event(other, "BTC", t + timedelta(seconds=400), 1, 2),      # 340 s: outside 300 s
        perp_event(other, "BTC", t + timedelta(seconds=20), 0, -1),      # opposite direction
        perp_event(other, "ETH", t + timedelta(seconds=5), 0, 1),        # other instrument
        perp_event(other, "BTC", t, 0, 1),                               # same instant
    ]
    store.ingest("hl|lead", L, {"x": 1}, coverage_from=None, coverage_complete=False)
    store.ingest("hl|other", others_evs, {"x": 1}, coverage_from=None, coverage_complete=False)
    res = op.observe(store, since=t - timedelta(days=1))
    assert res["new_observations"] == 1 and res["same_second_ignored"] == 1
    (row,) = store.db.execute("SELECT leader_ref, lag_s FROM candidate_observations").fetchall()
    assert row["leader_ref"] == L[1].event_id and row["lag_s"] == 30.0  # nearest leader trade
    store.close()


def test_verification_never_fetches_and_never_verifies_without_events(tmp_path):
    store = DiscoveryStore(str(tmp_path / "v.sqlite"))
    lead, ghost = sc.hl("v-leader"), sc.hl("v-ghost")
    for i in range(3):
        store.record_observation("hypercore:mainnet", lead.key, ghost.key, f"l{i}", f"c{i}", 5)
    op.promote(store)
    res = op.verify(store, window_start=T0, now=T0)
    assert res["verified"] == [] and res["pending_collection"][0]["candidate"] == ghost.key
    assert store.candidate_rows()[0]["status"] == "PROMOTED"
    store.close()


def test_cli_synthetic_writes_report(tmp_path, capsys):
    assert op.main(["synthetic", "--workdir", str(tmp_path)]) == 0
    assert (tmp_path / "synthetic-report.json").exists()


def test_observation_counts_decisions_not_fills(tmp_path):
    store = DiscoveryStore(str(tmp_path / "d.sqlite"))
    lead, cand = sc.hl("dec-leader"), sc.hl("dec-cand")
    store.add_hl_leader(lead, "test")
    t = T0
    # one decision = 30 fills in the same instant; another decision 2 h later
    L = [perp_event(lead, "BTC", t, i, i + 1) for i in range(30)]
    L += [perp_event(lead, "BTC", t + timedelta(hours=2), 30, 31)]
    C = [perp_event(cand, "BTC", t + timedelta(seconds=10 + k), k, k + 1) for k in range(5)]
    C += [perp_event(cand, "BTC", t + timedelta(hours=2, seconds=20), 5, 6)]
    store.ingest("hl|l", L, {"x": 1}, coverage_from=None, coverage_complete=False)
    store.ingest("hl|c", C, {"x": 1}, coverage_from=None, coverage_complete=False)
    res = op.observe(store, since=t - timedelta(days=1))
    assert res["new_observations"] == 2  # two decisions, not 30 fills / 6 trades
    assert op.promote(store)["promoted_total"] == 0
    store.close()
