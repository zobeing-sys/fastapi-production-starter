"""Read-only Discovery API (contract v1). Standalone app; NOT mounted in the FomoCopy API.

* GET only. No route creates, changes or deletes anything.
* Bearer token ``DISCOVERY_API_TOKEN`` required; when unset every request gets 503
  (fail closed).
* Every response carries the research envelope: ``mode = DISCOVERY_RESEARCH``,
  ``read_only = true``, ``trading = disabled``, ``user_facing = false``.
* Inference labels are research output (FD-15/FD-16): every non-confirmed label carries the
  statement that it is correlation only. The word "copier" is never used as a label.

Run locally (research only):  uvicorn discovery.api:app_from_env --factory
"""

from __future__ import annotations

import hmac
import json
import os

from fastapi import Depends, FastAPI, Header, HTTPException, Query

from discovery.attribution import platform_status
from discovery.budget import HeliusCreditBudget, HyperliquidDiscoveryBudget
from discovery.core.copy_detection import POLICY_VERSION, CopyLabel
from discovery.core.identity import IdentityError, WalletRef
from discovery.store import DiscoveryStore

CONTRACT_VERSION = "discovery-api-v1"
CORRELATION_NOTE = "Correlation only: not a confirmed copier."
ENVELOPE = {
    "contract": CONTRACT_VERSION,
    "mode": "DISCOVERY_RESEARCH",
    "read_only": True,
    "trading": "disabled",
    "user_facing": False,
}


def _env(data: dict) -> dict:
    return {**ENVELOPE, **data}


def create_app(store: DiscoveryStore, *, token: str | None, environ: dict | None = None) -> FastAPI:
    app = FastAPI(title="FomoCopy Discovery (research, read-only)", version=CONTRACT_VERSION,
                  docs_url=None, redoc_url=None, openapi_url=None)
    env = os.environ if environ is None else environ

    def auth(authorization: str | None = Header(default=None)) -> None:
        if not token:
            raise HTTPException(503, "discovery api token not configured (fail closed)")
        expected = f"Bearer {token}"
        if not authorization or not hmac.compare_digest(authorization, expected):
            raise HTTPException(401, "unauthorized")

    def wallet_or_404(wallet_key: str) -> WalletRef:
        try:
            return WalletRef.parse(wallet_key)
        except (IdentityError, ValueError):
            raise HTTPException(404, "unknown wallet") from None

    @app.get("/discovery/v1/status", dependencies=[Depends(auth)])
    def status() -> dict:
        hl = HyperliquidDiscoveryBudget(store, environ=env)
        he = HeliusCreditBudget(store, environ=env)
        return _env({
            "policy_version": POLICY_VERSION,
            "events": store.event_count(),
            "research_wallets": [w.key for w in store.research_wallets()],
            "hl_leaders": len(store.hl_leaders()),
            "budgets": {
                "hyperliquid": {"max_weight_per_minute": hl.per_minute,
                                "rolling_window_limit": hl.window_limit,
                                "max_weight_per_day": hl.per_day,
                                "shared_limiter_work_class": "MULTICHAIN_DISCOVERY (P3)"},
                "helius": he.snapshot(),
            },
        })

    @app.get("/discovery/v1/wallets/{wallet_key}", dependencies=[Depends(auth)])
    def wallet(wallet_key: str) -> dict:
        w = wallet_or_404(wallet_key)
        events = store.events_for(w.key)
        if not events and w.key not in {x.key for x in store.research_wallets()}:
            raise HTTPException(404, "unknown wallet")
        return _env({
            "wallet_key": w.key,
            "chain": w.chain.value,
            "address": w.address,
            "event_count": len(events),
            "first_event_at": events[0].occurred_at.isoformat() if events else None,
            "last_event_at": events[-1].occurred_at.isoformat() if events else None,
            "platform": platform_status(store, w),
        })

    @app.get("/discovery/v1/wallets/{wallet_key}/events", dependencies=[Depends(auth)])
    def wallet_events(wallet_key: str, limit: int = Query(100, ge=1, le=500)) -> dict:
        w = wallet_or_404(wallet_key)
        out = []
        for e in store.events_for(w.key)[-limit:]:
            a = store.attribution_for(e.event_id)
            out.append({
                "event_id": e.event_id,
                "instrument_key": e.instrument.key,
                "action": e.action.value,
                "direction": e.direction.value,
                "size_delta": str(e.size_delta),
                "price": str(e.price) if e.price is not None else None,
                "notional_quote": str(e.notional_quote) if e.notional_quote is not None else None,
                "quote_asset": e.quote_asset,
                "occurred_at": e.occurred_at.isoformat(),
                "source": {"chain": e.source.chain_value, "tx_id": e.source.tx_id,
                           "component": e.source.component, "block_ref": e.source.block_ref},
                "consistency": e.extra.get("consistency", "VERIFIED"),
                "evidence": {"evidence_id": e.evidence.evidence_id,
                             "source": e.evidence.effective_source.value,
                             "is_fixture": e.evidence.source.value == "FIXTURE"},
                "attribution": None if a is None else {
                    "headline": a["headline"],
                    "execution_app": a["execution_app"],
                    "execution_app_verified": bool(a["execution_app_verified"]),
                    "protocols": json.loads(a["protocols_json"]),
                    "reasons": json.loads(a["reasons_json"]),
                },
            })
        return _env({"wallet_key": w.key, "events": out})

    @app.get("/discovery/v1/candidates", dependencies=[Depends(auth)])
    def candidates(leader_key: str | None = None) -> dict:
        rows = store.candidate_rows(leader_key)
        return _env({"candidates": [
            {"leader_key": r["leader_key"], "candidate_key": r["candidate_key"],
             "chain": r["chain"], "status": r["status"], "observations": r["observations"]}
            for r in rows]})

    @app.get("/discovery/v1/inferences", dependencies=[Depends(auth)])
    def inferences(leader_key: str | None = None, label: str | None = None) -> dict:
        if label is not None and label not in CopyLabel.__members__:
            raise HTTPException(422, "unknown label")
        out = []
        for r in store.inference_rows(leader_key, label):
            confirmed = r["label"] == CopyLabel.CONFIRMED_BY_DIRECT_EVIDENCE.value
            out.append({
                "leader_key": r["leader_key"],
                "follower_key": r["follower_key"],
                "label": r["label"],
                "policy_version": r["policy_version"],
                "policy_status": "PROVISIONAL_OFFLINE_RESEARCH_ONLY",
                "coverage_complete": bool(r["coverage_complete"]),
                "features": json.loads(r["features_json"]),
                "reasons": json.loads(r["reasons_json"]),
                "counter_evidence": json.loads(r["counter_json"]),
                "statement": None if confirmed else CORRELATION_NOTE,
                "run_id": r["run_id"],
                "created_at": r["created_at"],
            })
        return _env({"inferences": out})

    return app


def app_from_env() -> FastAPI:
    path = os.environ.get("DISCOVERY_DB_PATH")
    if not path:
        raise RuntimeError("DISCOVERY_DB_PATH is required")
    return create_app(DiscoveryStore(path), token=os.environ.get("DISCOVERY_API_TOKEN"))
