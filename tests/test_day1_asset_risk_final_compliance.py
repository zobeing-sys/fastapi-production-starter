"""
FomoCopy V1 - Asset Risk final compliance (PostgreSQL integration).

Every market payload here is a synthetic fixture shaped like the documented
Hyperliquid info responses (metaAndAssetCtxs, l2Book); no network request
is made and nothing is sent to an exchange. Assets are uniquely named and
removed afterwards.

NO TRADING. NO SIGNING. NO ORDERS.
"""

from __future__ import annotations

import inspect
import threading
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import text

from app.db.session import create_engine_from_settings, create_session_factory
from app.models.asset_registry import RISK_CATEGORIES, AssetRegistry
from app.services import asset_risk_market_evidence as market
from app.services.asset_registry_service import register_asset
from app.services.asset_risk_certification import (
    RiskCertificationRefused,
    RiskReviewRefused,
    certify_risk_normal,
    critical_evidence_status,
    review_elevated_risk,
)
from app.services.asset_risk_coverage import ensure_category_rows
from app.services.asset_risk_gate import evaluate_asset_risk_gate
from app.services.asset_risk_health import run_asset_risk_check
from app.services.asset_risk_policy import (
    CRITICAL_COVERAGE_CATEGORIES,
    CRITICAL_COVERAGE_VERIFIED,
    FAIL_HARD,
    FAIL_SOFT,
    PASS,
    RISK_COVERAGE_INCOMPLETE,
    RISK_POLICY_VERSION,
    UNAVAILABLE,
    AssetRiskPolicy,
)
from app.services.asset_risk_service import record_risk_warning
from app.services.critical_evidence import (
    MARKET_IDENTIFIER_PREFIX,
    EvidenceThresholds,
    asset_risk_evidence,
)
from app.services.rate_limit_priority import (
    HYPERLIQUID_INFO,
    configure_rate_limit_store,
)

POLICY = AssetRiskPolicy()
REVIEWER = "risk-reviewer@test"


# ---------------------------------------------------------------------------
# Fixture market data (documented response shapes, synthetic values)
# ---------------------------------------------------------------------------


def ctx(mark="100000", oracle="100000", mid="100000", volume="900000000"):
    return {"markPx": mark, "oraclePx": oracle, "midPx": mid,
            "dayNtlVlm": volume, "funding": "0.0000125", "openInterest": "10",
            "premium": "0.0", "prevDayPx": "99000", "impactPxs": None}


def meta(*entries):
    universe, ctxs = [], []
    for name, overrides, context in entries:
        universe.append({"name": name, "szDecimals": 5, "maxLeverage": 40,
                         **overrides})
        ctxs.append(context)
    return [{"universe": universe, "marginTables": [], "collateralToken": 0}, ctxs]


def book(coin, *, at=None, bid="99999", ask="100001", size="5", levels=5,
         step="1", empty_side=None, crossed=False):
    at = at or datetime.now(UTC)
    bid_px, ask_px, step_px = int(bid), int(ask), int(step)
    if crossed:
        bid_px, ask_px = ask_px + 1, bid_px
    bids = [{"px": str(bid_px - i * step_px), "sz": size, "n": 1}
            for i in range(levels)]
    asks = [{"px": str(ask_px + i * step_px), "sz": size, "n": 1}
            for i in range(levels)]
    if empty_side == "bids":
        bids = []
    if empty_side == "asks":
        asks = []
    return {"coin": coin, "time": int(at.timestamp() * 1000), "levels": [bids, asks]}


class FixtureHyperliquid:
    """Records every request; serves only read-only info responses."""

    def __init__(self, coin, *, meta_payload=None, book_payload=None,
                 meta_error=None, book_error=None):
        self.coin = coin
        self.meta_payload = meta_payload or meta((coin, {}, ctx()))
        self.book_payload = book_payload
        self.meta_error = meta_error
        self.book_error = book_error
        self.requests: list[dict] = []

    def __call__(self, body):
        self.requests.append(dict(body))
        if body["type"] == "metaAndAssetCtxs":
            if self.meta_error:
                raise self.meta_error
            return self.meta_payload
        if body["type"] == "l2Book":
            if self.book_error:
                raise self.book_error
            return self.book_payload or book(self.coin)
        raise AssertionError(f"Unexpected request type {body['type']}")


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
def assets(factory, engine):
    """Create committed, uniquely named Hyperliquid perp assets."""
    created: list = []

    def add(symbol=None):
        coin = symbol or f"T{uuid4().hex[:8].upper()}"
        with factory.begin() as session:
            asset = register_asset(session, asset_symbol=coin,
                                   market_identifier=MARKET_IDENTIFIER_PREFIX + coin)
            session.flush()
            ensure_category_rows(session, asset)
            created.append(asset.id)
            return asset.id, coin

    yield add
    if created:
        with engine.begin() as connection:
            connection.execute(text(
                "DELETE FROM asset_risk_events WHERE asset_registry_id = ANY(:ids)"
            ), {"ids": created})
            connection.execute(text(
                "DELETE FROM asset_registry WHERE id = ANY(:ids)"
            ), {"ids": created})


def produce(factory, asset_id, fetch, *, now=None, policy=POLICY):
    return market.run_asset_market_evidence(
        factory, fetch=fetch, policy=policy, only_asset_ids=[asset_id],
        now=(lambda: now) if now else market.utc_now)


def load(factory, asset_id) -> AssetRegistry:
    session = factory()
    return session, session.get(AssetRegistry, asset_id)


def state(factory, asset_id):
    with factory() as session:
        asset = session.get(AssetRegistry, asset_id)
        return asset.risk_state, asset.authorization_state, asset.risk_coverage


def certify(factory, asset_id, *, now=None, reviewer=REVIEWER):
    with factory.begin() as session:
        asset = session.get(AssetRegistry, asset_id)
        return certify_risk_normal(session, asset=asset, reviewed_by=reviewer,
                                   review_note="Reviewed fixture evidence",
                                   now=now, policy=POLICY).id


def gate(engine, asset_id, action="NEW_OPEN_LIVE", now=None):
    with engine.connect() as connection:
        return evaluate_asset_risk_gate(connection, asset_id=asset_id, action=action,
                                        now=now, policy=POLICY)


def open_events(engine, asset_id):
    with engine.connect() as connection:
        return [dict(r) for r in connection.execute(text("""
            SELECT risk_category, severity, review_status, previous_risk_state,
                   new_risk_state, source
            FROM asset_risk_events WHERE asset_registry_id = :a
            ORDER BY created_at
        """), {"a": asset_id}).mappings()]


def coverage_rows(engine, asset_id):
    with engine.connect() as connection:
        return {r["risk_category"]: dict(r) for r in connection.execute(text("""
            SELECT risk_category, status, source, source_reference, expires_at
            FROM asset_risk_category_coverage WHERE asset_registry_id = :a
        """), {"a": asset_id}).mappings()}


def set_authorization(engine, asset_id, value):
    """Test-only manual authorization (the code under test never does this)."""
    with engine.begin() as connection:
        connection.execute(text(
            "UPDATE asset_registry SET authorization_state = :v WHERE id = :a"
        ), {"v": value, "a": asset_id})


# ---------------------------------------------------------------------------
# Pure check evaluation (no database)
# ---------------------------------------------------------------------------


def evaluate(coin="BTC", meta_payload=None, book_payload=None, **kwargs):
    index = market.parse_meta_and_asset_ctxs(meta_payload or meta((coin, {}, ctx())))
    parsed = market.parse_l2_book(book_payload or book(coin), coin) \
        if book_payload is not False else None
    return market.evaluate_market_checks(coin, index, parsed, POLICY, **kwargs)


def test_healthy_market_passes_every_critical_check():
    checks = evaluate()
    assert {name: c["outcome"] for name, c in checks.items()} == {
        name: PASS for name in checks}
    assert market.category_coverage(checks) == {
        c: "VERIFIED" for c in CRITICAL_COVERAGE_CATEGORIES}


def test_invalid_book_is_unusable_evidence_not_a_pass():
    with pytest.raises(ValueError, match="crossed"):
        market.parse_l2_book(book("BTC", crossed=True), "BTC")
    with pytest.raises(ValueError, match="coin"):
        market.parse_l2_book(book("ETH"), "BTC")
    with pytest.raises(ValueError):
        market.parse_meta_and_asset_ctxs([{"universe": [{"name": "BTC"}]}, []])
    checks = evaluate(book_payload=False, book_error="RuntimeError")
    for name in ("MARKET_AVAILABILITY", "ORDER_BOOK_DEPTH", "SPREAD",
                 "EXECUTION_FEASIBILITY", "PRICE_INTEGRITY"):
        assert checks[name]["outcome"] == UNAVAILABLE
    assert market.category_coverage(checks)["SPREAD_RISK"] == "NOT_AVAILABLE"


def test_identity_requires_exact_unique_listing():
    checks = evaluate(coin="btc", meta_payload=meta(("BTC", {}, ctx())),
                      book_payload=False)
    assert checks["ASSET_IDENTITY"]["outcome"] == FAIL_HARD
    assert checks["ASSET_IDENTITY"]["case_insensitive_matches"] == ["BTC"]
    duplicate = meta(("BTC", {}, ctx()), ("BTC", {}, ctx()))
    assert evaluate(meta_payload=duplicate, book_payload=False)[
        "ASSET_IDENTITY"]["reason"] == "ambiguous"


def test_spread_depth_and_slippage_thresholds():
    edge = evaluate(book_payload=book("BTC", bid="99900", ask="100100"))
    assert edge["SPREAD"]["outcome"] == PASS               # exactly 20 bps
    wide = evaluate(book_payload=book("BTC", bid="99800", ask="100200"))
    assert wide["SPREAD"]["outcome"] == FAIL_SOFT          # 20 < 40 bps <= 200
    blown = evaluate(book_payload=book("BTC", bid="98000", ask="102000"))
    assert blown["SPREAD"]["outcome"] == FAIL_HARD         # 400 bps
    thin = evaluate(book_payload=book("BTC", size="0.01"))
    assert thin["ORDER_BOOK_DEPTH"]["outcome"] == FAIL_SOFT
    assert thin["EXECUTION_FEASIBILITY"]["outcome"] == FAIL_HARD  # cannot fill 10k
    steep = evaluate(book_payload=book("BTC", size="0.02", step="400", levels=20))
    assert steep["EXECUTION_FEASIBILITY"]["outcome"] == FAIL_SOFT


# ---------------------------------------------------------------------------
# 1. Unknown asset
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_unknown_asset_is_blocked_and_never_normal(engine, factory, assets):
    unregistered = MARKET_IDENTIFIER_PREFIX + f"NOPE{uuid4().hex[:6]}"
    with engine.connect() as connection:
        blocked = evaluate_asset_risk_gate(
            connection, market_identifier=unregistered, action="NEW_OPEN_LIVE")
        exit_ok = evaluate_asset_risk_gate(
            connection, market_identifier=unregistered, action="FULL_CLOSE")
    assert blocked["decision"] == "BLOCKED"
    assert blocked["reasons"] == ["asset_not_registered"]
    assert exit_ok["decision"] == "ALLOWED"

    asset_id, _ = assets()
    risk, authorization, coverage = state(factory, asset_id)
    assert risk == "RISK_UNKNOWN"
    assert authorization == "SHADOW_ONLY"
    assert coverage["status"] == RISK_COVERAGE_INCOMPLETE
    decision = gate(engine, asset_id)
    assert decision["decision"] == "BLOCKED"
    assert "risk_state:RISK_UNKNOWN" in decision["reasons"]


# ---------------------------------------------------------------------------
# 2. Missing evidence  /  8. Incomplete coverage
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_missing_evidence_refuses_certification(engine, factory, assets):
    asset_id, _ = assets()
    with pytest.raises(RiskCertificationRefused, match="evidence_snapshot:none"):
        certify(factory, asset_id)
    assert state(factory, asset_id)[0] == "RISK_UNKNOWN"


@pytest.mark.integration
def test_missing_critical_category_refuses_but_missing_noncritical_allows(
    engine, factory, assets
):
    asset_id, coin = assets()
    # Book unavailable: SPREAD / DEPTH / SLIPPAGE evidence missing.
    summary = produce(factory, asset_id, FixtureHyperliquid(
        coin, book_error=RuntimeError("Hyperliquid public info unavailable")))
    assert summary["results"][0]["coverage"]["SPREAD_RISK"] == "NOT_AVAILABLE"
    with pytest.raises(RiskCertificationRefused, match="coverage:SPREAD_RISK"):
        certify(factory, asset_id)
    assert state(factory, asset_id)[0] == "RISK_UNKNOWN"

    # Fresh complete critical evidence; the nine other categories stay
    # NOT_CONFIGURED and visible.
    produce(factory, asset_id, FixtureHyperliquid(coin))
    certify(factory, asset_id)
    risk, _, coverage = state(factory, asset_id)
    assert risk == "RISK_NORMAL"
    assert coverage["status"] == CRITICAL_COVERAGE_VERIFIED
    assert coverage["coverage_level"] == "PARTIALLY_SUPPORTED"
    assert coverage["risk_coverage_incomplete"] is True
    assert coverage["flags"] == [RISK_COVERAGE_INCOMPLETE]
    assert coverage["fully_screened"] is False
    assert set(coverage["critical_categories"].values()) == {"SUPPORTED"}
    assert set(coverage["non_critical_categories"].values()) == {"NOT_CONFIGURED"}
    assert len(coverage["non_critical_categories"]) == len(RISK_CATEGORIES) - 7


# ---------------------------------------------------------------------------
# 3. Expired evidence
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_expired_evidence_refuses_certification_and_blocks_gate(
    engine, factory, assets
):
    asset_id, coin = assets()
    old = datetime.now(UTC) - timedelta(seconds=POLICY.evidence_ttl_seconds + 60)
    stale = FixtureHyperliquid(coin, book_payload=book(coin, at=old))
    produce(factory, asset_id, stale, now=old)
    with pytest.raises(RiskCertificationRefused, match="evidence_snapshot:expired"):
        certify(factory, asset_id)

    # Certified on fresh evidence, then the evidence ages out: the stored
    # state stays RISK_NORMAL but the gate blocks until fresh evidence.
    produce(factory, asset_id, FixtureHyperliquid(coin))
    certify(factory, asset_id)
    set_authorization(engine, asset_id, "LIVE_AUTHORIZED")
    assert gate(engine, asset_id)["decision"] == "ALLOWED_EVIDENCE_ONLY"
    later = datetime.now(UTC) + timedelta(seconds=POLICY.evidence_ttl_seconds + 1)
    decision = gate(engine, asset_id, now=later)
    assert decision["decision"] == "BLOCKED"
    assert "critical_evidence:evidence_snapshot:expired" in decision["reasons"]
    assert any(r.startswith("critical_evidence:coverage:") for r in decision["reasons"])


@pytest.mark.integration
def test_expired_certification_lapses_to_unknown_with_audit(engine, factory, assets):
    asset_id, coin = assets()
    produce(factory, asset_id, FixtureHyperliquid(coin))
    certify(factory, asset_id)
    after_expiry = datetime.now(UTC) + timedelta(
        seconds=POLICY.certification_ttl_seconds + 5)
    produce(factory, asset_id,
            FixtureHyperliquid(coin, book_payload=book(coin, at=after_expiry)),
            now=after_expiry)
    risk, authorization, coverage = state(factory, asset_id)
    assert risk == "RISK_UNKNOWN"
    assert coverage["status"] == RISK_COVERAGE_INCOMPLETE
    assert authorization == "SHADOW_ONLY"
    lapse = [e for e in open_events(engine, asset_id)
             if e["risk_category"] == "CERTIFICATION_EXPIRED"]
    assert lapse and lapse[0]["previous_risk_state"] == "RISK_NORMAL"
    with engine.connect() as connection:
        assert connection.execute(text(
            "SELECT count(*) FROM audit_events WHERE target = :t "
            "AND action = 'asset_risk_certification_expired'"
        ), {"t": f"asset:{asset_id}"}).scalar_one() == 1


# ---------------------------------------------------------------------------
# 4-7. Market suspension, price integrity, liquidity, hard blocker priority
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_market_suspension_blocks(engine, factory, assets):
    asset_id, coin = assets()
    summary = produce(factory, asset_id, FixtureHyperliquid(
        coin, meta_payload=meta((coin, {"isDelisted": True}, ctx()))))
    result = summary["results"][0]
    assert result["risk_state"] == "RISK_BLOCKED"
    assert result["coverage"]["MARKET_SUSPENSION"] == "FAILED"
    events = open_events(engine, asset_id)
    assert events[-1]["risk_category"] == "MARKET_SUSPENSION"
    assert events[-1]["severity"] == "CRITICAL"
    with factory() as session:
        assert session.get(AssetRegistry, asset_id).market_status == "DELISTED"


@pytest.mark.integration
@pytest.mark.parametrize("mark,expected,severity", [
    ("108000", "RISK_BLOCKED", "CRITICAL"),   # 800 bps > 500 hard
    ("102000", "RISK_CAUTION", "WARNING"),    # 200 bps > 100 soft
])
def test_price_integrity_failure(engine, factory, assets, mark, expected, severity):
    asset_id, coin = assets()
    summary = produce(factory, asset_id, FixtureHyperliquid(
        coin, meta_payload=meta((coin, {}, ctx(mark=mark)))))
    assert summary["results"][0]["risk_state"] == expected
    assert summary["results"][0]["coverage"]["PRICE_INTEGRITY_RISK"] == "FAILED"
    event = [e for e in open_events(engine, asset_id)
             if e["risk_category"] == "PRICE_INTEGRITY_RISK"][0]
    assert event["severity"] == severity


@pytest.mark.integration
@pytest.mark.parametrize("volume,expected", [
    ("250000", "RISK_CAUTION"),   # below the 1M minimum
    ("0", "RISK_HIGH"),           # no traded volume at all
])
def test_liquidity_failure(engine, factory, assets, volume, expected):
    asset_id, coin = assets()
    summary = produce(factory, asset_id, FixtureHyperliquid(
        coin, meta_payload=meta((coin, {}, ctx(volume=volume)))))
    assert summary["results"][0]["risk_state"] == expected
    assert summary["results"][0]["coverage"]["LIQUIDITY_RISK"] == "FAILED"


@pytest.mark.integration
def test_hard_blocker_overrides_passing_scores(engine, factory, assets):
    asset_id, coin = assets()
    with factory.begin() as session:
        asset = session.get(AssetRegistry, asset_id)
        record_risk_warning(
            session, asset=asset, category="SECURITY_RISK", severity="WARNING",
            source="external-security-feed", evidence_summary="Exploit report",
            observed_at=datetime.now(UTC), source_reference="sec-1")
    # Every market check passes afterwards; the hard flag still dominates.
    summary = produce(factory, asset_id, FixtureHyperliquid(coin))
    assert summary["results"][0]["outcome"] == PASS
    assert summary["results"][0]["risk_state"] == "RISK_BLOCKED"
    with pytest.raises(RiskCertificationRefused, match="RISK_BLOCKED"):
        certify(factory, asset_id)
    set_authorization(engine, asset_id, "LIVE_AUTHORIZED")
    decision = gate(engine, asset_id)
    assert decision["decision"] == "BLOCKED"
    assert "hard_blocker:SECURITY_RISK" in decision["reasons"]

    # Identity uncertainty blocks even when every other input looks fine.
    other_id, other = assets()
    summary = produce(factory, other_id, FixtureHyperliquid(
        other, meta_payload=meta((other.lower(), {}, ctx()))))
    assert summary["results"][0]["risk_state"] == "RISK_BLOCKED"
    assert summary["results"][0]["coverage"]["UNVERIFIED_ASSET"] == "FAILED"


# ---------------------------------------------------------------------------
# 9. Reviewed certification  /  13. No automatic authorization
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_reviewed_certification_is_explicit_and_audited(engine, factory, assets):
    asset_id, coin = assets()
    produce(factory, asset_id, FixtureHyperliquid(coin))
    with factory.begin() as session:
        asset = session.get(AssetRegistry, asset_id)
        with pytest.raises(ValueError, match="reviewer"):
            certify_risk_normal(session, asset=asset, reviewed_by=" ",
                                review_note="x", policy=POLICY)
    event_id = certify(factory, asset_id)
    risk, authorization, coverage = state(factory, asset_id)
    assert risk == "RISK_NORMAL"
    assert authorization == "SHADOW_ONLY"      # certification never authorizes
    assert coverage["reviewed_by"] == REVIEWER
    assert coverage["policy_version"] == RISK_POLICY_VERSION
    with engine.connect() as connection:
        event = connection.execute(text(
            "SELECT * FROM asset_risk_events WHERE id = :i"), {"i": event_id}
        ).mappings().one()
        audit = connection.execute(text(
            "SELECT actor_id, after_state FROM audit_events WHERE target = :t "
            "AND action = 'asset_risk_certified_normal'"
        ), {"t": f"asset:{asset_id}"}).mappings().one()
    assert event["previous_risk_state"] == "RISK_UNKNOWN"
    assert event["new_risk_state"] == "RISK_NORMAL"
    assert event["source"] == f"review:{REVIEWER}"
    assert event["source_reference"].startswith("asset_risk_evidence_snapshots:")
    assert audit["actor_id"] == REVIEWER
    assert audit["after_state"]["authorization_unchanged"] is True

    # Certified but not LIVE_AUTHORIZED: the gate still blocks a live open.
    decision = gate(engine, asset_id)
    assert decision["decision"] == "BLOCKED"
    assert decision["reasons"] == ["authorization:SHADOW_ONLY"]
    set_authorization(engine, asset_id, "LIVE_AUTHORIZED")
    decision = gate(engine, asset_id)
    assert decision["decision"] == "ALLOWED_EVIDENCE_ONLY"
    assert decision["execution"] == "DISABLED"


@pytest.mark.integration
def test_no_automatic_asset_authorization(engine, factory, assets):
    btc_like_id, coin = assets()
    # BTC/ETH/SOL start LIVE_ELIGIBLE; nothing here may make them LIVE_AUTHORIZED.
    with factory() as session:
        before = session.get(AssetRegistry, btc_like_id).authorization_state
    produce(factory, btc_like_id, FixtureHyperliquid(coin))
    certify(factory, btc_like_id)
    produce(factory, btc_like_id, FixtureHyperliquid(
        coin, book_payload=book(coin, bid="98000", ask="102000")))
    with factory.begin() as session:
        review_elevated_risk(session, asset=session.get(AssetRegistry, btc_like_id),
                             reviewed_by=REVIEWER, decision="ACKNOWLEDGE",
                             note="seen", policy=POLICY)
    assert state(factory, btc_like_id)[1] == before
    with engine.connect() as connection:
        assert connection.execute(text(
            "SELECT count(*) FROM asset_registry "
            "WHERE id = :a AND authorization_state = 'LIVE_AUTHORIZED'"
        ), {"a": btc_like_id}).scalar_one() == 0
    for module in (market, __import__("app.services.asset_risk_certification",
                                      fromlist=["x"]),
                   __import__("app.services.asset_risk_gate", fromlist=["x"])):
        source = inspect.getsource(module)
        writes = source.replace("authorization_state ==", "")
        assert "authorization_state =" not in writes


# ---------------------------------------------------------------------------
# 10-11. Risk deterioration and recovery
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_risk_deterioration_blocks_entry_but_never_exits(engine, factory, assets):
    asset_id, coin = assets()
    produce(factory, asset_id, FixtureHyperliquid(coin))
    certify(factory, asset_id)
    set_authorization(engine, asset_id, "LIVE_AUTHORIZED")
    summary = produce(factory, asset_id, FixtureHyperliquid(
        coin, book_payload=book(coin, bid="98000", ask="102000")))
    assert summary["results"][0]["risk_state"] == "RISK_HIGH"
    events = [e for e in open_events(engine, asset_id) if e["severity"] != "INFO"]
    assert any(e["previous_risk_state"] == "RISK_NORMAL" for e in events)
    assert {e["review_status"] for e in events} == {"OPEN"}
    assert {e["risk_category"] for e in events} == {
        "MARKET_DEPTH_RISK", "SPREAD_RISK", "SLIPPAGE_RISK"}
    for action in ("NEW_OPEN_LIVE", "INCREASE", "AUTO_FALLBACK"):
        assert gate(engine, asset_id, action)["decision"] == "BLOCKED"
    for action in ("REDUCE", "FULL_CLOSE", "RECOVERY_CLOSE", "RECONCILIATION",
                   "SHADOW_OBSERVE"):
        assert gate(engine, asset_id, action)["decision"] == "ALLOWED"

    # The same failure on the next pass does not create duplicate events.
    produce(factory, asset_id, FixtureHyperliquid(
        coin, book_payload=book(coin, bid="98000", ask="102000")))
    assert len([e for e in open_events(engine, asset_id)
                if e["severity"] != "INFO"]) == len(events)


@pytest.mark.integration
def test_risk_recovery_requires_review_then_recertification(engine, factory, assets):
    asset_id, coin = assets()
    produce(factory, asset_id, FixtureHyperliquid(
        coin, meta_payload=meta((coin, {}, ctx(volume="250000")))))
    assert state(factory, asset_id)[0] == "RISK_CAUTION"

    # Evidence still failing: the review cannot resolve it.
    with factory.begin() as session, pytest.raises(RiskReviewRefused,
                                                    match="LIQUIDITY_RISK"):
        review_elevated_risk(session, asset=session.get(AssetRegistry, asset_id),
                             reviewed_by=REVIEWER, decision="RESOLVE_TO_UNKNOWN",
                             note="looks fine", policy=POLICY)
    # Healthy evidence alone never lowers risk.
    produce(factory, asset_id, FixtureHyperliquid(coin))
    assert state(factory, asset_id)[0] == "RISK_CAUTION"
    with pytest.raises(RiskCertificationRefused, match="RISK_CAUTION"):
        certify(factory, asset_id)

    with factory.begin() as session:
        outcome = review_elevated_risk(
            session, asset=session.get(AssetRegistry, asset_id),
            reviewed_by=REVIEWER, decision="RESOLVE_TO_UNKNOWN",
            note="Volume recovered", policy=POLICY)
    assert outcome["risk_state"] == "RISK_UNKNOWN"
    assert state(factory, asset_id)[0] == "RISK_UNKNOWN"
    certify(factory, asset_id)
    assert state(factory, asset_id)[0] == "RISK_NORMAL"
    history = [(e["previous_risk_state"], e["new_risk_state"])
               for e in open_events(engine, asset_id)]
    assert history == [("RISK_UNKNOWN", "RISK_CAUTION"),
                       ("RISK_CAUTION", "RISK_UNKNOWN"),
                       ("RISK_UNKNOWN", "RISK_NORMAL")]


# ---------------------------------------------------------------------------
# 12. Concurrent evaluations
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_concurrent_evaluations_are_serialized(engine, factory, assets):
    asset_id, coin = assets()
    now = datetime.now(UTC)
    failing = FixtureHyperliquid(coin, book_payload=book(coin, bid="98000",
                                                         ask="102000"))
    index = market.parse_meta_and_asset_ctxs(failing.meta_payload)
    parsed = market.parse_l2_book(failing.book_payload, coin)
    checks = market.evaluate_market_checks(coin, index, parsed, POLICY)
    errors: list = []
    barrier = threading.Barrier(6)

    def run(offset):
        try:
            barrier.wait(timeout=10)
            with factory.begin() as session:
                market.persist_asset_evidence(
                    session, session.get(AssetRegistry, asset_id), checks=checks,
                    source_time=now, collected_at=now + timedelta(milliseconds=offset),
                    policy=POLICY)
        except Exception as exc:  # pragma: no cover - surfaced below
            errors.append(exc)

    threads = [threading.Thread(target=run, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert errors == []
    events = [e for e in open_events(engine, asset_id) if e["severity"] != "INFO"]
    # One escalation per failing check category, not one per evaluation.
    assert sorted(e["risk_category"] for e in events) == [
        "MARKET_DEPTH_RISK", "SLIPPAGE_RISK", "SPREAD_RISK"]
    assert state(factory, asset_id)[0] == "RISK_HIGH"
    with engine.connect() as connection:
        assert connection.execute(text(
            "SELECT count(*) FROM asset_risk_evidence_snapshots "
            "WHERE asset_registry_id = :a"), {"a": asset_id}).scalar_one() == 6


@pytest.mark.integration
def test_concurrent_deterioration_wins_over_certification(engine, factory, assets):
    asset_id, coin = assets()
    produce(factory, asset_id, FixtureHyperliquid(coin))
    failing = FixtureHyperliquid(coin, book_payload=book(coin, bid="98000",
                                                         ask="102000"))
    index = market.parse_meta_and_asset_ctxs(failing.meta_payload)
    checks = market.evaluate_market_checks(
        coin, index, market.parse_l2_book(failing.book_payload, coin), POLICY)
    producer = factory()
    outcome: dict = {}
    try:
        market.persist_asset_evidence(
            producer, producer.get(AssetRegistry, asset_id), checks=checks,
            source_time=datetime.now(UTC), collected_at=datetime.now(UTC),
            policy=POLICY)

        def run_certifier():
            try:
                certify(factory, asset_id)
                outcome["result"] = "certified"
            except RiskCertificationRefused as exc:
                outcome["result"] = str(exc)

        thread = threading.Thread(target=run_certifier)
        thread.start()
        thread.join(timeout=1.0)
        assert thread.is_alive()          # blocked on the asset row lock
        producer.commit()
        thread.join(timeout=10)
    finally:
        producer.close()
    assert "RISK_HIGH" in outcome["result"]
    assert state(factory, asset_id)[0] == "RISK_HIGH"


# ---------------------------------------------------------------------------
# Rate-limit compliance  /  14. No real trading execution
# ---------------------------------------------------------------------------


@pytest.fixture
def hl_store(engine, monkeypatch):
    def clean():
        with engine.begin() as connection:
            for table in ("provider_rate_limit_ledger", "provider_rate_limit_status"):
                connection.execute(text(f"DELETE FROM {table} WHERE provider = :p"),
                                   {"p": HYPERLIQUID_INFO})

    clean()
    monkeypatch.setenv("HYPERLIQUID_INFO_MAX_WEIGHT_PER_MINUTE", "600")
    configure_rate_limit_store(engine, producer="asset-risk-test")
    yield engine
    configure_rate_limit_store(None, producer="tests")
    clean()


@pytest.mark.integration
def test_producer_uses_weighted_limiter_and_only_read_only_requests(
    engine, factory, assets, hl_store, monkeypatch
):
    from app.services import hyperliquid_account_state as client

    asset_id, coin = assets()
    sent: list[dict] = []
    fixture = FixtureHyperliquid(coin)

    def fake_send(body):
        sent.append(dict(body))
        return fixture(body)

    monkeypatch.setattr(client, "_send_info_request", fake_send)
    summary = market.run_asset_market_evidence(
        factory, policy=POLICY, only_asset_ids=[asset_id])
    assert summary["status"] == "AVAILABLE"
    assert [b["type"] for b in sent] == ["metaAndAssetCtxs", "l2Book"]
    with engine.connect() as connection:
        rows = connection.execute(text("""
            SELECT work_class, request_type, weight, priority
            FROM provider_rate_limit_ledger WHERE provider = :p ORDER BY id
        """), {"p": HYPERLIQUID_INFO}).all()
    assert [(r.work_class, r.request_type, r.weight, r.priority) for r in rows] == [
        ("ASSET_RISK_REFRESH", "metaAndAssetCtxs", 20, 2),
        ("ASSET_RISK_REFRESH", "l2Book", 2, 2),
    ]
    # The producer only ever reaches the read-only /info client.
    source = inspect.getsource(market)
    assert "/exchange" not in source
    assert "post_info_request" in source


@pytest.mark.integration
def test_rate_limit_denial_fails_closed_without_invented_data(
    engine, factory, assets, hl_store, monkeypatch
):
    from app.services import hyperliquid_account_state as client

    asset_id, coin = assets()
    produce(factory, asset_id, FixtureHyperliquid(coin))
    certify(factory, asset_id)
    monkeypatch.setenv("HYPERLIQUID_INFO_MAX_WEIGHT_PER_MINUTE", "10")  # P2 cap 5 < 20
    sent: list = []
    monkeypatch.setattr(client, "_send_info_request",
                        lambda body: sent.append(body) or {})
    summary = market.run_asset_market_evidence(
        factory, policy=POLICY, only_asset_ids=[asset_id])
    assert sent == []                                  # nothing reached the network
    assert summary["status"] == "UNAVAILABLE"
    assert summary["meta_error"].startswith("RateLimitDenied")
    rows = coverage_rows(engine, asset_id)
    critical = {rows[c]["status"] for c in CRITICAL_COVERAGE_CATEGORIES}
    assert critical == {"NOT_AVAILABLE"}
    # Missing evidence changes no risk state, but the gate fails closed.
    assert state(factory, asset_id)[0] == "RISK_NORMAL"
    set_authorization(engine, asset_id, "LIVE_AUTHORIZED")
    assert gate(engine, asset_id)["decision"] == "BLOCKED"


# ---------------------------------------------------------------------------
# Health separation (Master §56 vs the per-asset gate)
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_available_service_does_not_imply_safe_assets(engine, factory, assets):
    asset_id, coin = assets()
    with engine.begin() as connection:
        connection.execute(text("""
            INSERT INTO critical_evidence_checks
                (evidence_key, status, producer, checked_at, last_success_at,
                 measurement, updated_at)
            VALUES ('asset_risk', 'AVAILABLE', 'test', now(), now(),
                    CAST('{}' AS jsonb), now())
            ON CONFLICT (evidence_key) DO UPDATE SET status = 'AVAILABLE',
                checked_at = now()
        """))
    try:
        with engine.connect() as connection:
            evidence = asset_risk_evidence(connection, datetime.now(UTC),
                                           EvidenceThresholds(),
                                           source_state_status="VERIFIED")
        assert evidence["status"] == "VERIFIED"
        assert evidence["status_basis"] == "ASSET_RISK_SERVICE_AVAILABLE_AND_FRESH"
        assert evidence["risk_approval"] == "NOT_GRANTED_BY_HEALTH"
        assert evidence["asset_safety_implied"] is False
        assert gate(engine, asset_id)["decision"] == "BLOCKED"
    finally:
        with engine.begin() as connection:
            connection.execute(text(
                "DELETE FROM critical_evidence_checks "
                "WHERE evidence_key = 'asset_risk'"))


@pytest.mark.integration
def test_health_producer_reports_market_evidence_availability(
    engine, factory, assets, monkeypatch
):
    asset_id, coin = assets()
    fixture = FixtureHyperliquid(coin, meta_error=RuntimeError("down"))
    monkeypatch.setattr(market, "select_assets_for_refresh",
                        _scoped(market.select_assets_for_refresh, asset_id))
    try:
        down = run_asset_risk_check(factory, market_fetch=fixture, policy=POLICY)
        assert down["status"] == "UNAVAILABLE"
        assert down["market_evidence"]["meta_error"] == "RuntimeError"
        assert state(factory, asset_id)[0] == "RISK_UNKNOWN"
        up = run_asset_risk_check(factory, market_fetch=FixtureHyperliquid(coin),
                                  policy=POLICY)
        assert up["status"] == "AVAILABLE"
        assert up["market_evidence"]["outcomes"]["PASS"] == 1
        with engine.connect() as connection:
            status = connection.execute(text(
                "SELECT status FROM critical_evidence_checks "
                "WHERE evidence_key = 'asset_risk'")).scalar_one()
            evidence = critical_evidence_status(connection, asset_id,
                                                datetime.now(UTC), POLICY)
        assert status == "AVAILABLE"
        assert evidence["sufficient"] is True
        assert state(factory, asset_id)[0] == "RISK_UNKNOWN"   # never auto-NORMAL
    finally:
        with engine.begin() as connection:
            connection.execute(text(
                "DELETE FROM critical_evidence_checks "
                "WHERE evidence_key = 'asset_risk'"))


def _scoped(original, asset_id):
    def select(session, limit, only_asset_ids=None):
        return original(session, limit, [asset_id])
    return select
