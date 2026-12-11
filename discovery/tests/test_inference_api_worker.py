from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from discovery import worker
from discovery.api import CORRELATION_NOTE, create_app
from discovery.core.copy_detection import CopyLabel
from discovery.core.identity import Chain, WalletRef
from discovery.inference import run_inference

from .core.factory import T0, evm_addr
from .core.test_copy_detection import copy_cycles
from .helpers import store_at

LEADER = WalletRef.of(Chain.HYPERCORE_MAINNET, evm_addr("inf-leader"))
FOLLOWER = WalletRef.of(Chain.HYPERCORE_MAINNET, evm_addr("inf-follower"))
AS_OF = T0 + timedelta(days=10)
TOKEN = "test-token"


def seeded_store(tmp_path, *, complete=True):
    store = store_at(tmp_path)
    L, F = copy_cycles(LEADER, FOLLOWER, 20)
    since = AS_OF - timedelta(days=30)
    for w, evs in ((LEADER, L), (FOLLOWER, F)):
        store.ingest(f"hl:userFillsByTime|{w.key}", evs, {"last_time_ms": 1},
                     coverage_from=since if complete else None, coverage_complete=complete)
    for i in range(3):
        store.record_observation(Chain.HYPERCORE_MAINNET.value, LEADER.key, FOLLOWER.key,
                                 f"ref{i}", f"c{i}", 10.0)
    store.set_candidate_status(LEADER.key, FOLLOWER.key, "PROMOTED")
    return store


def test_inference_labels_correlation_never_confirmed(tmp_path):
    store = seeded_store(tmp_path)
    res = run_inference(store, as_of=AS_OF)
    assert res["policy_version"] == "copy-inference-0.1.0-provisional"
    (row,) = store.inference_rows()
    assert row["label"] in {CopyLabel.COPY_RELATIONSHIP_SUSPECTED.value,
                            CopyLabel.COPY_RELATIONSHIP_STRONGLY_SUPPORTED.value}
    assert row["label"] != CopyLabel.CONFIRMED_BY_DIRECT_EVIDENCE.value


def test_inference_without_full_coverage_is_insufficient(tmp_path):
    store = seeded_store(tmp_path, complete=False)
    run_inference(store, as_of=AS_OF)
    (row,) = store.inference_rows()
    assert row["label"] == CopyLabel.INSUFFICIENT_DATA.value


def client(store, token=TOKEN):
    return TestClient(create_app(store, token=token, environ={}))


def test_api_fails_closed_without_token_and_rejects_bad_token(tmp_path):
    store = store_at(tmp_path)
    assert client(store, token=None).get("/discovery/v1/status").status_code == 503
    c = client(store)
    assert c.get("/discovery/v1/status").status_code == 401
    assert c.get("/discovery/v1/status",
                 headers={"Authorization": "Bearer wrong"}).status_code == 401


def test_api_is_get_only_and_has_no_docs(tmp_path):
    app = create_app(store_at(tmp_path), token=TOKEN)
    methods = {m for r in app.routes for m in getattr(r, "methods", set())}
    assert methods <= {"GET", "HEAD"}
    c = client(store_at(tmp_path, "b.sqlite"))
    assert c.get("/docs").status_code == 404 and c.get("/openapi.json").status_code == 404
    h = {"Authorization": f"Bearer {TOKEN}"}
    assert c.post("/discovery/v1/status", headers=h).status_code == 405


def test_api_envelope_status_and_inference_statement(tmp_path):
    store = seeded_store(tmp_path)
    run_inference(store, as_of=AS_OF)
    c = client(store)
    h = {"Authorization": f"Bearer {TOKEN}"}
    s = c.get("/discovery/v1/status", headers=h).json()
    assert s["read_only"] is True and s["trading"] == "disabled" and s["user_facing"] is False
    assert s["budgets"]["helius"]["plan_verified"] is False  # no plan declared -> fail closed
    assert s["budgets"]["hyperliquid"]["max_weight_per_minute"] == 60
    inf = c.get("/discovery/v1/inferences", headers=h).json()["inferences"]
    assert inf and all(i["statement"] == CORRELATION_NOTE for i in inf)
    assert all(i["policy_status"] == "PROVISIONAL_OFFLINE_RESEARCH_ONLY" for i in inf)
    assert c.get("/discovery/v1/inferences?label=BOGUS", headers=h).status_code == 422
    w = c.get(f"/discovery/v1/wallets/{LEADER.key}", headers=h).json()
    assert w["event_count"] > 0 and w["platform"]["invo_profile"] == "NOT_AVAILABLE"
    ev = c.get(f"/discovery/v1/wallets/{LEADER.key}/events?limit=2", headers=h).json()
    assert len(ev["events"]) == 2 and ev["events"][0]["evidence"]["is_fixture"] is True
    cands = c.get("/discovery/v1/candidates", headers=h).json()["candidates"]
    assert cands[0]["status"] == "PROMOTED"
    assert c.get("/discovery/v1/wallets/nonsense", headers=h).status_code == 404


def test_worker_is_disabled_by_default(monkeypatch, tmp_path, capsys):
    monkeypatch.delenv("DISCOVERY_ENABLED", raising=False)
    monkeypatch.setenv("DISCOVERY_DB_PATH", str(tmp_path / "w.sqlite"))
    assert worker.main(["--once", "--solana", "--hl-verify", "--infer"]) == 0
    assert not (tmp_path / "w.sqlite").exists()


def test_worker_fails_closed_without_helius_plan(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("DISCOVERY_ENABLED", "true")
    monkeypatch.setenv("DISCOVERY_DB_PATH", str(tmp_path / "w.sqlite"))
    monkeypatch.delenv("HELIUS_PLAN_MONTHLY_CREDITS", raising=False)
    monkeypatch.setenv("HELIUS_RPC_URL", "https://example.invalid/")
    from discovery.store import DiscoveryStore

    from .core.factory import sol_addr

    s = DiscoveryStore(str(tmp_path / "w.sqlite"))
    s.add_research_wallet(WalletRef.of(Chain.SOLANA_MAINNET, sol_addr("w")), "test")
    s.close()
    assert worker.main(["--once", "--solana"]) == 0
    out = capsys.readouterr().out
    assert "plan_limits_unverified_fail_closed" in out


def test_worker_requires_once_flag():
    with pytest.raises(SystemExit):
        worker.main([])
