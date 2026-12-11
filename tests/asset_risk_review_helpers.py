"""
Test helpers for signed Asset Risk reviews.

Every key here is generated in memory for one test run and never written to
disk. No production key is generated, stored or used.

`purge_asset_risk_rows` is a TEST-ONLY cleanup: the append-only triggers on
audit/evidence/decision tables are bypassed with
`SET LOCAL session_replication_role = replica`, which needs a superuser (the
CI database role). Production code never does this. Only rows the test
created are removed, and they are always the tail of the decision chain
(tests run sequentially), so the chain of any remaining records stays valid.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import uuid4

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from sqlalchemy import text
from tools.reviewer.asset_risk_review_sign import sign_request

from app.models.asset_registry import AssetRegistry
from app.services import asset_risk_market_evidence as market
from app.services.asset_risk_certification import latest_snapshot
from app.services.asset_risk_certification import submit_signed_review as _submit
from app.services.asset_risk_policy import (
    RISK_POLICY_VERSION,
    SHADOW,
    AssetRiskPolicy,
)
from app.services.asset_risk_reviewers import register_reviewer

NO_SNAPSHOT_SHA = "0" * 64


@dataclass
class TestReviewer:
    __test__ = False  # not a pytest class

    reviewer_id: str
    private_key: Ed25519PrivateKey

    @property
    def public_key_b64(self) -> str:
        raw = self.private_key.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        return base64.b64encode(raw).decode("ascii")


def new_test_key() -> Ed25519PrivateKey:
    return Ed25519PrivateKey.generate()


def make_reviewer(factory, *, permissions=("CERTIFY", "REVIEW"),
                  reviewer_id: str | None = None) -> TestReviewer:
    reviewer = TestReviewer(reviewer_id or f"test-reviewer-{uuid4().hex[:10]}",
                            new_test_key())
    with factory.begin() as session:
        register_reviewer(session, reviewer_id=reviewer.reviewer_id,
                          display_name="Test reviewer (in-memory key)",
                          public_key_b64=reviewer.public_key_b64,
                          permissions=list(permissions), created_by="pytest")
    return reviewer


def snapshot_ref(factory, asset_id) -> tuple[int, str]:
    with factory() as session:
        snapshot = latest_snapshot(session, asset_id)
    if snapshot is None:
        return 0, NO_SNAPSHOT_SHA
    return snapshot["id"], snapshot["content_sha256"] or NO_SNAPSHOT_SHA


def signed(factory, reviewer: TestReviewer, asset_id, *,
           decision="CERTIFY_RISK_NORMAL", scope=SHADOW,
           note="Reviewed fixture evidence", snapshot=None, issued_at=None,
           nonce=None, policy_version=RISK_POLICY_VERSION, key=None) -> dict:
    snapshot_id, snapshot_sha = snapshot or snapshot_ref(factory, asset_id)
    return sign_request(
        key or reviewer.private_key, reviewer_id=reviewer.reviewer_id,
        asset_id=str(asset_id), decision=decision, snapshot_id=snapshot_id,
        snapshot_sha256=snapshot_sha, policy_version=policy_version,
        approval_scope=scope, review_note=note, nonce=nonce, issued_at=issued_at)


def submit(factory, reviewer: TestReviewer, asset_id, **kwargs) -> dict:
    return _submit(factory, signed(factory, reviewer, asset_id, **kwargs)["request"])


def purge_asset_risk_rows(engine, *, asset_ids=(), reviewer_ids=()) -> None:
    """TEST-ONLY: remove rows created by a test (see module docstring)."""
    asset_ids = [str(a) for a in asset_ids]
    reviewer_ids = list(reviewer_ids)
    if not asset_ids and not reviewer_ids:
        return
    with engine.begin() as connection:
        connection.execute(text("SET LOCAL session_replication_role = replica"))
        params = {"a": asset_ids, "r": reviewer_ids}
        nonces = [row[0] for row in connection.execute(text("""
            SELECT nonce FROM asset_risk_certifications
            WHERE asset_registry_id::text = ANY(:a) OR reviewer_id = ANY(:r)
            UNION
            SELECT nonce FROM asset_risk_review_nonces WHERE reviewer_id = ANY(:r)
        """), params)]
        connection.execute(text("""
            DELETE FROM asset_risk_certifications
            WHERE asset_registry_id::text = ANY(:a) OR reviewer_id = ANY(:r)
        """), params)
        connection.execute(text(
            "DELETE FROM asset_risk_review_nonces WHERE nonce = ANY(:n)"),
            {"n": nonces})
        for table in ("asset_risk_events", "asset_risk_category_coverage",
                      "asset_risk_evidence_snapshots"):
            connection.execute(text(
                f"DELETE FROM {table} WHERE asset_registry_id::text = ANY(:a)"),
                params)
        connection.execute(text(
            "DELETE FROM asset_registry WHERE id::text = ANY(:a)"), params)
        connection.execute(text(
            "DELETE FROM risk_reviewers WHERE reviewer_id = ANY(:r)"), params)


# ---------------------------------------------------------------------------
# Synthetic collector payloads (documented Hyperliquid info response shapes)
# ---------------------------------------------------------------------------


def fixture_meta(coin: str, *, mark="100000", volume="900000000", **overrides):
    context = {"markPx": mark, "oraclePx": "100000", "midPx": "100000",
               "dayNtlVlm": volume, "funding": "0.0000125", "openInterest": "10",
               "premium": "0.0", "prevDayPx": "99000", "impactPxs": None}
    universe = [{"name": coin, "szDecimals": 5, "maxLeverage": 40, **overrides}]
    return [{"universe": universe, "marginTables": [], "collateralToken": 0},
            [context]]


def fixture_book(coin: str, *, at=None, bid="99999", ask="100001", size="5"):
    at = at or datetime.now(UTC)
    bids = [{"px": str(int(bid) - i), "sz": size, "n": 1} for i in range(5)]
    asks = [{"px": str(int(ask) + i), "sz": size, "n": 1} for i in range(5)]
    return {"coin": coin, "time": int(at.timestamp() * 1000), "levels": [bids, asks]}


def seed_collector_evidence(factory, asset_id, *, at=None, meta_payload=None,
                            book_payload="default", policy=None) -> dict:
    """Persist evidence through the authoritative collector evaluation path."""
    at = at or datetime.now(UTC)
    with factory.begin() as session:
        asset = session.get(AssetRegistry, asset_id)
        coin = asset.market_identifier.split(":", 1)[-1]
        return market.evaluate_and_persist(
            session, asset, meta_payload=meta_payload or fixture_meta(coin),
            book_payload=(fixture_book(coin, at=at) if book_payload == "default"
                          else book_payload),
            collected_at=at, policy=policy or AssetRiskPolicy())
