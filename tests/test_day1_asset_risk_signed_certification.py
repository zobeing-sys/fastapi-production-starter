"""
FomoCopy V1 - Secure Asset Risk certification (PostgreSQL integration).

Per-reviewer Ed25519 signatures, server-enforced validity window, single-use
nonces, collector-only evidence, legacy rejection, append-only audit with a
verified hash chain, safe revocation, and Mainnet policy approval FALSE.

Every reviewer key is generated in memory for the test and never written to
disk. No production key exists or is used. Market payloads are synthetic
fixtures in the documented Hyperliquid info response shapes; nothing is sent
to any network or exchange.

NO TRADING. NO ORDERS. NO FUNDS MOVEMENT.
"""

from __future__ import annotations

import base64
import threading
import time
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.core.config import get_settings
from app.db.session import create_engine_from_settings, create_session_factory
from app.main import create_app
from app.models.asset_registry import AssetRegistry
from app.services import asset_risk_certification as certification
from app.services import asset_risk_market_evidence as market
from app.services import asset_risk_policy
from app.services.asset_registry_service import register_asset
from app.services.asset_risk_certification import (
    RiskCertificationRefused,
    submit_signed_review,
)
from app.services.asset_risk_coverage import ensure_category_rows
from app.services.asset_risk_gate import evaluate_asset_risk_gate
from app.services.asset_risk_policy import (
    CRITICAL_CHECK_NAMES,
    CRITICAL_COVERAGE_VERIFIED,
    MAINNET,
    RISK_POLICY_VERSION,
    SHADOW,
    AssetRiskPolicy,
    policy_approved_for,
)
from app.services.asset_risk_reviewer_cli import public_key_b64_from_file
from app.services.asset_risk_reviewers import (
    SIGNATURE_MAX_AGE_SECONDS,
    SIGNATURE_MAX_FUTURE_SKEW_SECONDS,
    ReviewRejected,
    ReviewRequest,
    revoke_reviewer,
    verify_certification_chain,
)
from app.services.critical_evidence import MARKET_IDENTIFIER_PREFIX
from app.services.service_incidents import global_health_evidence
from tests.asset_risk_review_helpers import (
    fixture_book,
    fixture_meta,
    make_reviewer,
    new_test_key,
    purge_asset_risk_rows,
    seed_collector_evidence,
    signed,
    submit,
)

POLICY = AssetRiskPolicy()
SERVICE_TOKEN = "signed-certification-test-token-0123456789"

pytestmark = pytest.mark.integration


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def engine(migrated_postgres):
    engine = create_engine_from_settings(migrated_postgres)
    yield engine
    engine.dispose()


@pytest.fixture
def factory(engine):
    return create_session_factory(engine)


@pytest.fixture
def env(engine, factory):
    """Committed assets and reviewers, purged after the test (test-only)."""
    assets: list = []
    reviewers: list = []

    def asset():
        coin = f"S{uuid4().hex[:8].upper()}"
        with factory.begin() as session:
            row = register_asset(session, asset_symbol=coin,
                                 market_identifier=MARKET_IDENTIFIER_PREFIX + coin)
            session.flush()
            ensure_category_rows(session, row)
            assets.append(row.id)
            return row.id

    def reviewer(**kwargs):
        made = make_reviewer(factory, **kwargs)
        reviewers.append(made.reviewer_id)
        return made

    yield asset, reviewer
    purge_asset_risk_rows(engine, asset_ids=assets, reviewer_ids=reviewers)


def asset_row(factory, asset_id) -> AssetRegistry:
    with factory() as session:
        row = session.get(AssetRegistry, asset_id)
        session.expunge(row)
        return row


def certifications(engine, asset_id) -> list[dict]:
    with engine.connect() as connection:
        return [dict(r) for r in connection.execute(text(
            "SELECT * FROM asset_risk_certifications WHERE asset_registry_id = :a "
            "ORDER BY id"), {"a": asset_id}).mappings()]


def rejections(engine, asset_id) -> list[str]:
    with engine.connect() as connection:
        return [r["after_state"]["code"] for r in connection.execute(text(
            "SELECT after_state FROM audit_events WHERE target = :t "
            "AND action = 'asset_risk_review_rejected' ORDER BY id"
        ), {"t": f"asset:{asset_id}"}).mappings()]


def gate(engine, asset_id, action="NEW_OPEN_LIVE", now=None):
    with engine.connect() as connection:
        return evaluate_asset_risk_gate(connection, asset_id=asset_id, action=action,
                                        now=now, policy=POLICY)


def set_authorization(engine, asset_id, value):
    """Test-only manual authorization (the code under test never does this)."""
    with engine.begin() as connection:
        connection.execute(text(
            "UPDATE asset_registry SET authorization_state = :v WHERE id = :a"
        ), {"v": value, "a": asset_id})


def chain_status(engine) -> dict:
    with engine.connect() as connection:
        return verify_certification_chain(connection)


def with_signature(request: ReviewRequest, signature: str) -> ReviewRequest:
    return ReviewRequest(**{**request.__dict__, "signature": signature})


# ---------------------------------------------------------------------------
# 1. Valid certification
# ---------------------------------------------------------------------------


def test_valid_certification(engine, factory, env):
    new_asset, new_reviewer = env
    asset_id, reviewer = new_asset(), new_reviewer()
    seed_collector_evidence(factory, asset_id)
    authorization_before = asset_row(factory, asset_id).authorization_state

    result = submit(factory, reviewer, asset_id)

    row = asset_row(factory, asset_id)
    assert result["risk_state"] == row.risk_state == "RISK_NORMAL"
    assert row.authorization_state == authorization_before    # never authorizes
    assert row.risk_coverage["status"] == CRITICAL_COVERAGE_VERIFIED
    assert row.risk_coverage["approval_scope"] == SHADOW
    assert row.risk_coverage["reviewed_by"] == reviewer.reviewer_id
    (record,) = certifications(engine, asset_id)
    assert record["id"] == row.risk_coverage["certification_record_id"]
    assert record["decision"] == "CERTIFY_RISK_NORMAL"
    assert record["policy_version"] == RISK_POLICY_VERSION
    assert record["approval_scope"] == SHADOW
    # Validity window is the server's: accepted_at + certification TTL.
    assert record["valid_until"] - record["accepted_at"] == timedelta(
        seconds=POLICY.certification_ttl_seconds)
    with factory() as session:
        snapshot = certification.latest_snapshot(session, asset_id)
    assert record["snapshot_id"] == snapshot["id"]
    assert record["snapshot_sha256"] == snapshot["content_sha256"]
    assert chain_status(engine)["status"] == "VERIFIED"
    with engine.connect() as connection:
        audit = connection.execute(text(
            "SELECT actor_id, actor_type, after_state FROM audit_events "
            "WHERE target = :t AND action = 'asset_risk_certified_normal'"
        ), {"t": f"asset:{asset_id}"}).mappings().one()
    assert audit["actor_id"] == f"reviewer:{reviewer.reviewer_id}"
    assert audit["actor_type"] == "user"
    assert audit["after_state"]["nonce"] == record["nonce"]
    assert audit["after_state"]["authorization_unchanged"] is True
    # Shadow certification never opens a live action.
    decision = gate(engine, asset_id)
    assert decision["decision"] == "BLOCKED"
    assert decision["execution"] == "DISABLED"
    assert decision["certification_valid"] is True


# ---------------------------------------------------------------------------
# 2. Invalid signature
# ---------------------------------------------------------------------------


def test_invalid_signature(engine, factory, env):
    new_asset, new_reviewer = env
    asset_id, reviewer = new_asset(), new_reviewer()
    seed_collector_evidence(factory, asset_id)

    good = signed(factory, reviewer, asset_id)["request"]
    raw = bytearray(base64.b64decode(good.signature))
    raw[0] ^= 0x01
    flipped = with_signature(good, base64.b64encode(bytes(raw)).decode())
    garbage = with_signature(good, "not-base64!!")
    # A valid signature over a different decision: any field change breaks it.
    other = signed(factory, reviewer, asset_id, decision="RESOLVE_TO_UNKNOWN",
                   nonce=good.nonce, issued_at=good.issued_at)["request"]
    swapped = with_signature(good, other.signature)
    note_changed = ReviewRequest(**{**good.__dict__, "review_note": "edited"})
    # Signed for this asset, replayed against a different asset.
    other_asset = ReviewRequest(**{**good.__dict__, "asset_id": str(new_asset())})

    for request in (flipped, garbage, swapped, note_changed, other_asset):
        with pytest.raises(ReviewRejected) as caught:
            submit_signed_review(factory, request)
        assert caught.value.code == "invalid_signature"
        assert caught.value.status == 401
    assert asset_row(factory, asset_id).risk_state == "RISK_UNKNOWN"
    assert certifications(engine, asset_id) == []
    assert rejections(engine, asset_id) == ["invalid_signature"] * 4
    # Nothing was consumed: the genuine request still works once.
    assert submit_signed_review(factory, good)["risk_state"] == "RISK_NORMAL"


# ---------------------------------------------------------------------------
# 3. Wrong reviewer
# ---------------------------------------------------------------------------


def test_wrong_reviewer(engine, factory, env):
    new_asset, new_reviewer = env
    asset_id = new_asset()
    alice, mallory = new_reviewer(), new_reviewer()
    review_only = new_reviewer(permissions=("REVIEW",))
    seed_collector_evidence(factory, asset_id)

    # Not on the allowlist at all.
    stranger = type(alice)(f"unlisted-{uuid4().hex[:8]}", new_test_key())
    with pytest.raises(ReviewRejected, match="unknown_reviewer"):
        submit(factory, stranger, asset_id)
    # Claims Alice's identity, signs with Mallory's key.
    with pytest.raises(ReviewRejected, match="invalid_signature"):
        submit(factory, alice, asset_id, key=mallory.private_key)
    # Claims Alice's identity with a fresh, unregistered key.
    with pytest.raises(ReviewRejected, match="invalid_signature"):
        submit(factory, alice, asset_id, key=new_test_key())
    # Allowlisted, but without CERTIFY permission.
    with pytest.raises(ReviewRejected) as caught:
        submit(factory, review_only, asset_id)
    assert caught.value.code == "reviewer_not_permitted"
    assert caught.value.status == 403
    assert asset_row(factory, asset_id).risk_state == "RISK_UNKNOWN"
    assert certifications(engine, asset_id) == []


# ---------------------------------------------------------------------------
# 4. Expired signature
# ---------------------------------------------------------------------------


def test_expired_signature(engine, factory, env):
    new_asset, new_reviewer = env
    asset_id, reviewer = new_asset(), new_reviewer()
    seed_collector_evidence(factory, asset_id)
    now = int(time.time())

    with pytest.raises(ReviewRejected, match="signature_expired"):
        submit(factory, reviewer, asset_id,
               issued_at=now - SIGNATURE_MAX_AGE_SECONDS - 5)
    with pytest.raises(ReviewRejected, match="signature_from_future"):
        submit(factory, reviewer, asset_id,
               issued_at=now + SIGNATURE_MAX_FUTURE_SKEW_SECONDS + 30)
    assert certifications(engine, asset_id) == []
    # Inside the window: accepted.
    assert submit(factory, reviewer, asset_id, issued_at=now - 30)[
        "risk_state"] == "RISK_NORMAL"


# ---------------------------------------------------------------------------
# 5. Replayed nonce
# ---------------------------------------------------------------------------


def test_replayed_nonce(engine, factory, env):
    new_asset, new_reviewer = env
    asset_id, reviewer = new_asset(), new_reviewer()
    seed_collector_evidence(factory, asset_id)

    request = signed(factory, reviewer, asset_id)["request"]
    submit_signed_review(factory, request)
    with pytest.raises(ReviewRejected, match="nonce_reused"):
        submit_signed_review(factory, request)

    # A refused (but authentic) request also burns its nonce.
    refused = signed(factory, reviewer, asset_id, snapshot=(0, "f" * 64))["request"]
    with pytest.raises(ReviewRejected, match="snapshot_not_latest"):
        submit_signed_review(factory, refused)
    with pytest.raises(ReviewRejected, match="nonce_reused"):
        submit_signed_review(factory, refused)
    # Same nonce, re-signed with different content: still a replay.
    resigned = signed(factory, reviewer, asset_id, nonce=request.nonce)["request"]
    with pytest.raises(ReviewRejected, match="nonce_reused"):
        submit_signed_review(factory, resigned)
    assert len(certifications(engine, asset_id)) == 1


# ---------------------------------------------------------------------------
# 6. Revoked key
# ---------------------------------------------------------------------------


def test_revoked_key(engine, factory, env):
    new_asset, new_reviewer = env
    asset_id, reviewer = new_asset(), new_reviewer()
    seed_collector_evidence(factory, asset_id)
    submit(factory, reviewer, asset_id)
    authorization_before = asset_row(factory, asset_id).authorization_state

    with factory.begin() as session:
        outcome = revoke_reviewer(session, reviewer_id=reviewer.reviewer_id,
                                  revoked_by="operator-test", reason="key rotated")
    assert outcome["lapsed_assets"] == [str(asset_id)]
    row = asset_row(factory, asset_id)
    assert row.risk_state == "RISK_UNKNOWN"
    assert row.authorization_state == authorization_before
    with pytest.raises(ReviewRejected, match="reviewer_revoked"):
        submit(factory, reviewer, asset_id)
    # Revocation is idempotent and audited once.
    with factory.begin() as session:
        revoke_reviewer(session, reviewer_id=reviewer.reviewer_id,
                        revoked_by="operator-test", reason="again")
    with engine.connect() as connection:
        assert connection.execute(text(
            "SELECT count(*) FROM audit_events WHERE action = "
            "'asset_risk_reviewer_revoked' AND target = :t"
        ), {"t": f"asset:reviewer:{reviewer.reviewer_id}"}).scalar_one() == 1
    # The database refuses reactivation, key substitution and deletion.
    for statement in (
        "UPDATE risk_reviewers SET status = 'ACTIVE' WHERE reviewer_id = :r",
        "UPDATE risk_reviewers SET public_key = public_key || '' , "
        "key_fingerprint = 'x' WHERE reviewer_id = :r",
        "DELETE FROM risk_reviewers WHERE reviewer_id = :r",
    ):
        with pytest.raises(DBAPIError), engine.begin() as connection:
            connection.execute(text(statement), {"r": reviewer.reviewer_id})
    # The historical record still verifies against the revoked key.
    assert chain_status(engine)["status"] == "VERIFIED"


def test_revocation_serializes_with_in_flight_certification(engine, factory, env):
    new_asset, new_reviewer = env
    asset_id, reviewer = new_asset(), new_reviewer()
    seed_collector_evidence(factory, asset_id)
    request = signed(factory, reviewer, asset_id)["request"]
    revoker = factory()
    outcome: dict = {}
    try:
        revoke_reviewer(revoker, reviewer_id=reviewer.reviewer_id,
                        revoked_by="operator-test", reason="compromised")

        def run():
            try:
                submit_signed_review(factory, request)
                outcome["result"] = "certified"
            except ReviewRejected as exc:
                outcome["result"] = exc.code

        thread = threading.Thread(target=run)
        thread.start()
        thread.join(timeout=1.0)
        assert thread.is_alive()      # waits on the reviewer row lock
        revoker.commit()
        thread.join(timeout=10)
    finally:
        revoker.close()
    assert outcome["result"] == "reviewer_revoked"
    assert asset_row(factory, asset_id).risk_state == "RISK_UNKNOWN"


# ---------------------------------------------------------------------------
# 7. Stale evidence
# ---------------------------------------------------------------------------


def test_stale_evidence(engine, factory, env):
    new_asset, new_reviewer = env
    asset_id, reviewer = new_asset(), new_reviewer()
    old = datetime.now(UTC) - timedelta(seconds=POLICY.evidence_ttl_seconds + 30)
    seed_collector_evidence(factory, asset_id, at=old)
    with pytest.raises(RiskCertificationRefused, match="evidence_snapshot:expired"):
        submit(factory, reviewer, asset_id)

    # Signed against evidence that newer evidence has since replaced.
    seed_collector_evidence(factory, asset_id)
    early = signed(factory, reviewer, asset_id)["request"]
    seed_collector_evidence(factory, asset_id)
    with pytest.raises(ReviewRejected, match="snapshot_not_latest"):
        submit_signed_review(factory, early)
    assert asset_row(factory, asset_id).risk_state == "RISK_UNKNOWN"

    # Certified, then the evidence ages out: the gate fails closed.
    submit(factory, reviewer, asset_id)
    later = datetime.now(UTC) + timedelta(seconds=POLICY.evidence_ttl_seconds + 1)
    decision = gate(engine, asset_id, now=later)
    assert decision["decision"] == "BLOCKED"
    assert "critical_evidence:evidence_snapshot:expired" in decision["reasons"]


# ---------------------------------------------------------------------------
# 8. Forged evidence
# ---------------------------------------------------------------------------


def _insert_raw_snapshot(engine, asset_id, *, producer, checks, raw_inputs,
                         content_sha256=None):
    now = datetime.now(UTC)
    row = {"asset_registry_id": asset_id, "policy_version": RISK_POLICY_VERSION,
           "source": market.EVIDENCE_SOURCE, "producer": producer,
           "source_time": now, "collected_at": now,
           "expires_at": now + timedelta(seconds=POLICY.evidence_ttl_seconds),
           "outcome": "PASS", "checks": checks, "raw_inputs": raw_inputs}
    digest = content_sha256 or market.snapshot_content_sha256(row)
    import json

    with engine.begin() as connection:
        connection.execute(text("""
            INSERT INTO asset_risk_evidence_snapshots
                (asset_registry_id, policy_version, source, producer, source_time,
                 collected_at, expires_at, outcome, checks, raw_inputs,
                 content_sha256)
            VALUES (:a, :v, :s, :p, :st, :c, :e, 'PASS', CAST(:checks AS jsonb),
                    CAST(:raw AS jsonb), :h)
        """), {"a": asset_id, "v": RISK_POLICY_VERSION, "s": market.EVIDENCE_SOURCE,
               "p": producer, "st": now, "c": now, "e": row["expires_at"],
               "checks": json.dumps(checks), "raw": json.dumps(raw_inputs),
               "h": digest})


def test_forged_evidence(engine, factory, env):
    new_asset, new_reviewer = env
    asset_id, reviewer = new_asset(), new_reviewer()
    coin = asset_row(factory, asset_id).asset_symbol
    seed_collector_evidence(factory, asset_id)  # coverage rows are genuine
    passing = {n: {"outcome": "PASS"} for n in CRITICAL_CHECK_NAMES}
    genuine_raw = market.evaluate_from_raw(
        coin, market.parse_meta_and_asset_ctxs(fixture_meta(coin)),
        fixture_book(coin), datetime.now(UTC), POLICY)["raw_inputs"]
    wide_raw = market.evaluate_from_raw(
        coin, market.parse_meta_and_asset_ctxs(fixture_meta(coin)),
        fixture_book(coin, bid="98000", ask="102000"), datetime.now(UTC),
        POLICY)["raw_inputs"]

    def attempt(expected):
        with pytest.raises(ReviewRejected) as caught:
            submit(factory, reviewer, asset_id)
        assert caught.value.code == "evidence_not_trusted"
        assert expected in caught.value.detail

    # (a) Bare caller-built checks with no raw provider inputs.
    with factory.begin() as session:
        now = datetime.now(UTC)
        market.persist_asset_evidence(
            session, session.get(AssetRegistry, asset_id), checks=passing,
            source_time=now, collected_at=now, policy=POLICY)
    attempt("raw_inputs_unusable")
    # (b) Written by something other than the authoritative collector.
    _insert_raw_snapshot(engine, asset_id, producer="manual-import",
                         checks=passing, raw_inputs=genuine_raw)
    attempt("not_from_collector")
    # (c) Collector-labelled, internally hashed, but the stored PASS results
    #     contradict the raw order book (a 400 bps spread).
    _insert_raw_snapshot(engine, asset_id, producer=market.COLLECTOR_ID,
                         checks=passing, raw_inputs=wide_raw)
    attempt("recompute_mismatch:SPREAD")
    # (d) Content no longer matches its recorded hash.
    _insert_raw_snapshot(engine, asset_id, producer=market.COLLECTOR_ID,
                         checks=passing, raw_inputs=genuine_raw,
                         content_sha256="a" * 64)
    attempt("hash_mismatch")
    assert asset_row(factory, asset_id).risk_state == "RISK_UNKNOWN"
    assert certifications(engine, asset_id) == []


# ---------------------------------------------------------------------------
# 9. Legacy certification bypass
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("coverage,problem", [
    ({"status": "RISK_COVERAGE_COMPLETE"}, "certification:missing_or_legacy"),
    ({"status": "CRITICAL_COVERAGE_VERIFIED"}, "certification:missing_or_legacy"),
    ({"status": "CRITICAL_COVERAGE_VERIFIED", "certification_record_id": 9_000_000},
     "certification:record_missing"),
])
def test_legacy_certification_bypass(engine, factory, env, coverage, problem):
    new_asset, _ = env
    asset_id = new_asset()
    seed_collector_evidence(factory, asset_id)
    import json

    with engine.begin() as connection:   # a pre-0023 / hand-written NORMAL row
        connection.execute(text(
            "UPDATE asset_registry SET risk_state = 'RISK_NORMAL', "
            "authorization_state = 'LIVE_AUTHORIZED', "
            "risk_coverage = CAST(:c AS json) WHERE id = :a"
        ), {"c": json.dumps(coverage), "a": asset_id})
    decision = gate(engine, asset_id)
    assert decision["decision"] == "BLOCKED"
    assert problem in decision["reasons"]
    # Risk-reducing exits stay available.
    for action in ("REDUCE", "FULL_CLOSE", "RECOVERY_CLOSE"):
        assert gate(engine, asset_id, action)["decision"] == "ALLOWED"
    with engine.connect() as connection:
        health = global_health_evidence(connection, feed_status="VERIFIED")
    assert health["state"] in ("REQUIRES_REVIEW", "SAFE_MODE")
    assert "asset_risk_normal_without_coverage" in health["reasons"]
    assert "asset_live_authorized_without_verified_risk" in health["reasons"]
    with engine.begin() as connection:   # restore before the shared-DB teardown
        connection.execute(text(
            "UPDATE asset_registry SET risk_state = 'RISK_UNKNOWN', "
            "authorization_state = 'SHADOW_ONLY' WHERE id = :a"), {"a": asset_id})


def test_signed_certification_invalid_after_policy_change(
    engine, factory, env, monkeypatch
):
    new_asset, new_reviewer = env
    asset_id, reviewer = new_asset(), new_reviewer()
    seed_collector_evidence(factory, asset_id)
    submit(factory, reviewer, asset_id)
    monkeypatch.setattr(certification, "RISK_POLICY_VERSION", "asset-risk-v9.9.9")
    assert "certification:policy_version_changed" in gate(engine, asset_id)["reasons"]
    monkeypatch.undo()
    expired = datetime.now(UTC) + timedelta(
        seconds=POLICY.certification_ttl_seconds + 5)
    assert "certification:expired" in gate(engine, asset_id, now=expired)["reasons"]


def test_migration_0023_lapses_unsigned_normal_assets(
    engine, factory, env, migrated_postgres
):
    from alembic import command

    from tests.helpers import alembic_config

    new_asset, _ = env
    asset_id = new_asset()
    config = alembic_config()
    get_settings.cache_clear()
    command.downgrade(config, "0022_asset_risk_evidence")
    try:
        with engine.begin() as connection:
            connection.execute(text(
                "UPDATE asset_registry SET risk_state = 'RISK_NORMAL', "
                "risk_coverage = CAST(:c AS json) WHERE id = :a"
            ), {"c": '{"status": "RISK_COVERAGE_COMPLETE"}', "a": asset_id})
    finally:
        command.upgrade(config, "head")
        get_settings.cache_clear()
    assert asset_row(factory, asset_id).risk_state == "RISK_UNKNOWN"
    with engine.connect() as connection:
        assert connection.execute(text(
            "SELECT count(*) FROM audit_events WHERE target = :t AND action = "
            "'asset_risk_unsigned_certification_lapsed'"
        ), {"t": f"asset:{asset_id}"}).scalar_one() == 1


# ---------------------------------------------------------------------------
# 10. Concurrent certification
# ---------------------------------------------------------------------------


def test_concurrent_certification(engine, factory, env):
    new_asset, new_reviewer = env
    asset_id, reviewer = new_asset(), new_reviewer()
    seed_collector_evidence(factory, asset_id)

    # The same signed request raced from 6 threads: exactly one is accepted.
    request = signed(factory, reviewer, asset_id)["request"]
    results: list = []
    barrier = threading.Barrier(6)

    def race(req):
        barrier.wait(timeout=10)
        try:
            results.append(submit_signed_review(factory, req)["risk_state"])
        except ReviewRejected as exc:
            results.append(exc.code)

    threads = [threading.Thread(target=race, args=(request,)) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert sorted(results) == ["RISK_NORMAL"] + ["nonce_reused"] * 5

    # Distinct signed requests raced: serialized, one linear chain, no fork.
    barrier = threading.Barrier(4)
    results.clear()
    requests = [signed(factory, reviewer, asset_id)["request"] for _ in range(4)]
    threads = [threading.Thread(target=race, args=(r,)) for r in requests]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert results.count("RISK_NORMAL") == 4
    records = certifications(engine, asset_id)
    assert len(records) == 5
    assert len({r["prev_record_hash"] for r in records}) == 5
    assert asset_row(factory, asset_id).risk_coverage[
        "certification_record_id"] == records[-1]["id"]
    assert chain_status(engine)["status"] == "VERIFIED"
    # Earlier records are superseded, not valid in parallel.
    with engine.connect() as connection:
        older = certification.current_certification(
            connection, {"id": asset_id, "risk_coverage": {
                "status": CRITICAL_COVERAGE_VERIFIED,
                "certification_record_id": records[0]["id"]}},
            datetime.now(UTC))
    assert "certification:superseded" in older["problems"]


# ---------------------------------------------------------------------------
# 11. Audit tampering
# ---------------------------------------------------------------------------


APPEND_ONLY = ("audit_events", "asset_risk_certifications",
               "asset_risk_evidence_snapshots", "asset_risk_review_nonces")


def test_audit_tampering(engine, factory, env):
    new_asset, new_reviewer = env
    asset_id, reviewer = new_asset(), new_reviewer()
    seed_collector_evidence(factory, asset_id)
    submit(factory, reviewer, asset_id)
    (record,) = certifications(engine, asset_id)

    # Database-enforced: no UPDATE, DELETE or TRUNCATE, even for the owner.
    for table in APPEND_ONLY:
        for statement in (f"UPDATE {table} SET {_any_column(table)}",
                          f"DELETE FROM {table}", f"TRUNCATE {table} CASCADE"):
            with engine.connect() as connection:
                transaction = connection.begin()   # never committed
                try:
                    with pytest.raises(DBAPIError, match="append-only"):
                        connection.execute(text(statement))
                finally:
                    transaction.rollback()

    # A privileged attacker who bypasses the triggers is still detected by
    # the hash chain and signature re-verification (rolled back afterwards).
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            connection.execute(text("SET LOCAL session_replication_role = replica"))
            connection.execute(text(
                "UPDATE asset_risk_certifications SET approval_scope = 'MAINNET' "
                "WHERE id = :i"), {"i": record["id"]})
            connection.execute(text("SET LOCAL session_replication_role = origin"))
            tampered = verify_certification_chain(connection)
            assert tampered["status"] == "INTEGRITY_FAILURE"
            assert f"record:{record['id']}:hash_mismatch" in tampered["errors"]
            assert f"record:{record['id']}:payload_mismatch" in tampered["errors"]
            health = global_health_evidence(connection, feed_status="VERIFIED")
            assert "asset_risk_certification_integrity" in health["reasons"]
            assert health["state"] in ("REQUIRES_REVIEW", "SAFE_MODE")
        finally:
            transaction.rollback()
    assert chain_status(engine)["status"] == "VERIFIED"


def _any_column(table: str) -> str:
    return {"audit_events": "action = action",
            "asset_risk_certifications": "decision = decision",
            "asset_risk_evidence_snapshots": "outcome = outcome",
            "asset_risk_review_nonces": "payload_sha256 = payload_sha256"}[table]


# ---------------------------------------------------------------------------
# 12. Mainnet policy not approved
# ---------------------------------------------------------------------------


def test_mainnet_policy_not_approved(engine, factory, env, monkeypatch):
    new_asset, new_reviewer = env
    asset_id, reviewer = new_asset(), new_reviewer()
    seed_collector_evidence(factory, asset_id)

    assert policy_approved_for(SHADOW) is True
    assert policy_approved_for(MAINNET) is False
    # No environment switch exists for Mainnet approval.
    monkeypatch.setenv("FOMOCOPY_ASSET_RISK_MAINNET_APPROVED", "true")
    monkeypatch.setenv("FOMOCOPY_ASSET_RISK_POLICY_MAINNET", "true")
    assert policy_approved_for(MAINNET) is False

    with pytest.raises(ReviewRejected) as caught:
        submit(factory, reviewer, asset_id, scope=MAINNET)
    assert caught.value.code == "policy_not_approved_for_scope"
    assert certifications(engine, asset_id) == []

    submit(factory, reviewer, asset_id, scope=SHADOW)
    set_authorization(engine, asset_id, "LIVE_AUTHORIZED")
    decision = gate(engine, asset_id)
    assert decision["decision"] == "BLOCKED"
    assert set(decision["reasons"]) == {"policy_not_approved_for_mainnet",
                                        "certification_scope:SHADOW"}
    assert decision["policy_mainnet_approved"] is False

    # Only a code change approving the version (simulated here) plus a
    # MAINNET-scope signed certification opens the evidence-only gate, and
    # execution stays DISABLED even then.
    monkeypatch.setattr(asset_risk_policy, "MAINNET_APPROVED_POLICY_VERSIONS",
                        frozenset({RISK_POLICY_VERSION}))
    submit(factory, reviewer, asset_id, scope=MAINNET)
    decision = gate(engine, asset_id)
    assert decision["decision"] == "ALLOWED_EVIDENCE_ONLY"
    assert decision["execution"] == "DISABLED"
    set_authorization(engine, asset_id, "SHADOW_ONLY")


# ---------------------------------------------------------------------------
# Not exposed to ordinary users: HTTP surface
# ---------------------------------------------------------------------------


@pytest.fixture
def client(migrated_postgres, monkeypatch):
    monkeypatch.setenv("BACKEND_SERVICE_TOKEN", SERVICE_TOKEN)
    get_settings.cache_clear()
    with TestClient(create_app(get_settings())) as test_client:
        yield test_client
    get_settings.cache_clear()


def test_endpoint_requires_reviewer_signature_not_just_service_token(
    engine, factory, env, client
):
    new_asset, new_reviewer = env
    asset_id, reviewer = new_asset(), new_reviewer()
    seed_collector_evidence(factory, asset_id)
    service = {"Authorization": f"Bearer {SERVICE_TOKEN}"}
    url = f"/service/assets/{asset_id}/risk-reviews"

    latest = client.get(f"/service/assets/{asset_id}/risk-evidence/latest",
                        headers=service)
    assert latest.status_code == 200
    evidence = latest.json()
    assert evidence["approved_scopes"] == [SHADOW]
    assert evidence["critical_evidence_sufficient"] is True

    body = signed(factory, reviewer, asset_id)["body"]
    # No transport token at all.
    assert client.post(url, json=body).status_code in (401, 403)
    # Service token alone (what any backend caller holds): refused.
    assert client.post(url, json=body, headers=service).status_code == 422
    # Forged reviewer headers: refused.
    package = signed(factory, reviewer, asset_id,
                     snapshot=(evidence["snapshot_id"], evidence["snapshot_sha256"]))
    forged = {**package["headers"],
              "X-Reviewer-Signature": base64.b64encode(b"x" * 64).decode()}
    refused = client.post(url, json=package["body"], headers={**service, **forged})
    assert refused.status_code == 401
    assert refused.json()["detail"] == "invalid_signature"
    # Correctly signed by an allowlisted reviewer: accepted.
    package = signed(factory, reviewer, asset_id,
                     snapshot=(evidence["snapshot_id"], evidence["snapshot_sha256"]))
    accepted = client.post(url, json=package["body"],
                           headers={**service, **package["headers"]})
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["execution"] == "DISABLED"
    assert asset_row(factory, asset_id).risk_state == "RISK_NORMAL"
    # Replaying the identical HTTP request: refused.
    replay = client.post(url, json=package["body"],
                         headers={**service, **package["headers"]})
    assert replay.status_code == 401
    assert replay.json()["detail"] == "nonce_reused"
    # Reviewer administration has no HTTP route.
    paths = set(client.app.openapi()["paths"])
    assert "/service/assets/{asset_id}/risk-reviews" in paths
    assert not any("reviewer" in p for p in paths)


def test_reviewer_cli_refuses_private_keys(tmp_path):
    fake = tmp_path / "not-a-real-key.pem"
    fake.write_text("-----BEGIN PRIVATE KEY-----\nAAAA\n-----END PRIVATE KEY-----\n")
    with pytest.raises(SystemExit, match="PRIVATE"):
        public_key_b64_from_file(str(fake))


# ---------------------------------------------------------------------------
# F1. Canonical asset ids: a signature is accepted only over the canonical
# (lowercase, hyphenated) UUID, so every accepted decision re-verifies in
# verify_certification_chain, which rebuilds the payload from the stored id.
# ---------------------------------------------------------------------------


def nonce_consumed(engine, nonce: str) -> bool:
    with engine.connect() as connection:
        return connection.execute(text(
            "SELECT count(*) FROM asset_risk_review_nonces WHERE nonce = :n"
        ), {"n": nonce}).scalar_one() == 1


def non_canonical(asset_id, form: str) -> str:
    canonical = str(asset_id)
    letters = [i for i, c in enumerate(canonical) if c in "abcdef"]
    if form in ("uppercase", "mixed-case") and not letters:
        # ~1e-6 chance for a random UUID: digits only, so no case variant.
        pytest.skip("UUID has no hex letters; case variants impossible")
    if form == "uppercase":
        return canonical.upper()
    if form == "mixed-case":
        # Upper-case every other hex LETTER (digits have no case), so the
        # result always differs from the canonical id and keeps lowercase too.
        upper = set(letters[::2])
        return "".join(c.upper() if i in upper else c
                       for i, c in enumerate(canonical))
    if form == "braces":
        return "{" + canonical + "}"
    if form == "no-hyphens":
        return canonical.replace("-", "")
    raise ValueError(form)


def test_canonical_lowercase_asset_id_accepted_and_chain_verifies(
    engine, factory, env
):
    new_asset, new_reviewer = env
    asset_id, reviewer = new_asset(), new_reviewer()
    seed_collector_evidence(factory, asset_id)
    canonical = str(asset_id)
    assert canonical == canonical.lower()

    request = signed(factory, reviewer, canonical)["request"]
    assert request.asset_id == canonical
    result = submit_signed_review(factory, request)

    assert result["risk_state"] == asset_row(factory, asset_id).risk_state == (
        "RISK_NORMAL")
    (record,) = certifications(engine, asset_id)
    assert record["nonce"] == request.nonce
    status = chain_status(engine)
    assert status["status"] == "VERIFIED", status["errors"]


@pytest.mark.parametrize("form", ["uppercase", "mixed-case", "braces", "no-hyphens"])
def test_non_canonical_asset_id_rejected_before_any_record(
    engine, factory, env, form
):
    new_asset, new_reviewer = env
    asset_id, reviewer = new_asset(), new_reviewer()
    seed_collector_evidence(factory, asset_id)
    variant = non_canonical(asset_id, form)
    assert variant != str(asset_id)

    # Genuinely signed by an allowlisted reviewer over the variant id.
    request = signed(factory, reviewer, variant)["request"]
    assert request.asset_id == variant
    with pytest.raises(ReviewRejected) as excinfo:
        submit_signed_review(factory, request)
    assert excinfo.value.code == "invalid_request"
    assert excinfo.value.status == 422
    assert "canonical" in excinfo.value.detail

    # Rejected before the nonce is consumed or any decision is recorded.
    assert not nonce_consumed(engine, request.nonce)
    assert certifications(engine, asset_id) == []
    assert asset_row(factory, asset_id).risk_state == "RISK_UNKNOWN"
    assert chain_status(engine)["status"] == "VERIFIED"

    # The same decision over the canonical id is then accepted.
    result = submit(factory, reviewer, str(asset_id))
    assert result["risk_state"] == "RISK_NORMAL"
    assert len(certifications(engine, asset_id)) == 1
    assert chain_status(engine)["status"] == "VERIFIED"


def test_replay_and_case_variant_of_accepted_request_refused(engine, factory, env):
    new_asset, new_reviewer = env
    asset_id, reviewer = new_asset(), new_reviewer()
    seed_collector_evidence(factory, asset_id)

    request = signed(factory, reviewer, str(asset_id))["request"]
    submit_signed_review(factory, request)
    # Exact replay: the nonce is already consumed.
    with pytest.raises(ReviewRejected, match="nonce_reused"):
        submit_signed_review(factory, request)
    # Same nonce, re-signed over an uppercase id: refused by format first,
    # never reaches the nonce table or the chain.
    variant = signed(factory, reviewer, str(asset_id).upper(),
                     nonce=request.nonce)["request"]
    with pytest.raises(ReviewRejected) as excinfo:
        submit_signed_review(factory, variant)
    assert excinfo.value.code == "invalid_request"
    assert len(certifications(engine, asset_id)) == 1
    status = chain_status(engine)
    assert status["status"] == "VERIFIED", status["errors"]


def test_endpoint_rejects_uppercase_asset_id_path(engine, factory, env, client):
    new_asset, new_reviewer = env
    asset_id, reviewer = new_asset(), new_reviewer()
    seed_collector_evidence(factory, asset_id)
    service = {"Authorization": f"Bearer {SERVICE_TOKEN}"}
    upper = str(asset_id).upper()

    package = signed(factory, reviewer, upper)
    refused = client.post(f"/service/assets/{upper}/risk-reviews",
                          json=package["body"],
                          headers={**service, **package["headers"]})
    assert refused.status_code == 422
    assert refused.json()["detail"] == "invalid_request"
    assert not nonce_consumed(engine, package["request"].nonce)
    assert certifications(engine, asset_id) == []
    assert asset_row(factory, asset_id).risk_state == "RISK_UNKNOWN"


@pytest.mark.parametrize("form", ["uppercase", "mixed-case"])
def test_signing_tool_refuses_non_canonical_asset_id(tmp_path, form):
    from cryptography.hazmat.primitives import serialization as ser
    from tools.reviewer.asset_risk_review_sign import main as sign_main

    key_file = tmp_path / "reviewer.key.pem"     # in-memory test key, tmp dir
    key_file.write_bytes(new_test_key().private_bytes(
        ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.NoEncryption()))
    # Fixed id with hex letters, so every case variant really differs.
    asset_id = "3f2504e0-4f89-41d3-9a0c-0305e82c3301"
    args = ["--private-key-file", str(key_file), "--reviewer-id", "admin-1",
            "--decision", "CERTIFY_RISK_NORMAL", "--snapshot-id", "1",
            "--snapshot-sha256", "a" * 64, "--policy-version", RISK_POLICY_VERSION,
            "--approval-scope", SHADOW, "--review-note", "test"]

    with pytest.raises(SystemExit, match="canonical lowercase UUID"):
        sign_main([*args, "--asset-id", non_canonical(asset_id, form)])
    assert sign_main([*args, "--asset-id", str(asset_id)]) == 0
