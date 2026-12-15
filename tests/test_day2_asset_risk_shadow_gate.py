"""F2: the SHADOW_NEW_OPEN action of the Asset Risk gate. SHADOW ONLY.

Market payloads are synthetic fixtures; nothing reaches a network or an
exchange. Reviewer keys are generated in memory for one test.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.core.config import get_settings
from app.db.session import create_engine_from_settings, create_session_factory
from app.decision.entry_quality import GOOD, MOVED, TOO_LATE
from app.decision.reasons import ENTRY_QUALITY_UNAVAILABLE
from app.main import create_app
from app.models.asset_registry import (
    AUTHORIZATION_STATES,
    RISK_STATES,
    AssetRegistry,
)
from app.services import asset_risk_policy
from app.services.asset_registry_service import register_asset
from app.services.asset_risk_coverage import ensure_category_rows
from app.services.asset_risk_gate import (
    ALLOWED_SHADOW_ONLY,
    ALLOWED_SHADOW_WITH_CAUTION_LIMITS,
    RISK_INCREASING,
    RISK_REDUCING,
    SHADOW_NEW_OPEN,
    ShadowCautionContext,
    caution_limit_reasons,
    evaluate_asset_risk_gate,
)
from app.services.asset_risk_policy import AssetRiskPolicy
from app.services.asset_risk_service import record_risk_warning
from app.services.critical_evidence import MARKET_IDENTIFIER_PREFIX
from tests.asset_risk_review_helpers import (
    fixture_meta,
    make_reviewer,
    purge_asset_risk_rows,
    seed_collector_evidence,
    submit,
)

POLICY = AssetRiskPolicy()
D = Decimal
WITHIN = ShadowCautionContext(
    requested_notional=D("10"), base_unit=D("10"), caution_positions=0,
    entry_quality=GOOD,
)
LIVE_REASONS_ONLY_SHADOW = [
    "policy_not_approved_for_mainnet", "certification_scope:SHADOW",
    "authorization:SHADOW_ONLY",
]


# --- CAUTION limits (pure) -------------------------------------------------


@pytest.mark.parametrize("change,reason", [
    ({}, None),
    ({"requested_notional": D("9.99")}, None),
    ({"requested_notional": D("10.01")}, "max_one_base_unit"),
    ({"requested_notional": D("0")}, "amount_invalid"),
    ({"requested_notional": D("-1")}, "amount_invalid"),
    ({"requested_notional": D("NaN")}, "amount_invalid"),
    ({"requested_notional": None}, "amount_invalid"),
    ({"base_unit": D("Infinity")}, "amount_invalid"),
    ({"base_unit": 10.0}, "amount_invalid"),
    ({"caution_positions": 1}, "max_one_caution_position"),
    ({"caution_positions": 2}, "max_one_caution_position"),
    ({"caution_positions": -1}, "position_count_invalid"),
    ({"caution_positions": None}, "position_count_invalid"),
    ({"caution_positions": False}, "position_count_invalid"),
    ({"entry_quality": MOVED}, "entry_quality_not_good"),
    ({"entry_quality": TOO_LATE}, "entry_quality_not_good"),
    ({"entry_quality": ENTRY_QUALITY_UNAVAILABLE}, "entry_quality_not_good"),
    ({"entry_quality": None}, "entry_quality_not_good"),
])
def test_caution_limits(change, reason):
    expected = [f"caution_limit:{reason}"] if reason else []
    assert caution_limit_reasons(replace(WITHIN, **change)) == expected


def test_caution_limits_report_every_violation_and_need_a_context():
    assert caution_limit_reasons(None) == ["caution_limit:context_required"]
    assert caution_limit_reasons(ShadowCautionContext(
        D("20"), D("10"), 1, MOVED)) == [
        "caution_limit:max_one_base_unit",
        "caution_limit:max_one_caution_position",
        "caution_limit:entry_quality_not_good",
    ]


# --- Gate (PostgreSQL) -----------------------------------------------------


@pytest.fixture
def engine(migrated_postgres):
    engine = create_engine_from_settings(migrated_postgres)
    yield engine
    engine.dispose()


@pytest.fixture
def factory(engine):
    return create_session_factory(engine)


@pytest.fixture
def make_asset(engine, factory):
    """Build an asset in a risk state through the real producers."""
    assets, reviewers = [], []

    def warn(asset_id, category, severity):
        with factory.begin() as session:
            record_risk_warning(
                session, asset=session.get(AssetRegistry, asset_id),
                category=category, severity=severity, source="test-feed",
                evidence_summary="test warning", observed_at=datetime.now(UTC),
                source_reference=uuid4().hex)

    def make(state):
        coin = f"F{uuid4().hex[:8].upper()}"
        with factory.begin() as session:
            row = register_asset(session, asset_symbol=coin,
                                 market_identifier=MARKET_IDENTIFIER_PREFIX + coin)
            session.flush()
            ensure_category_rows(session, row)
            asset_id = row.id
        assets.append(asset_id)
        payload = {}
        if state == "RISK_CAUTION":
            payload["meta_payload"] = fixture_meta(coin, volume="250000")
        elif state == "RISK_HIGH":
            payload["meta_payload"] = fixture_meta(coin, volume="0")
        elif state == "RISK_BLOCKED":
            payload["meta_payload"] = fixture_meta(coin, mark="108000")
        seed_collector_evidence(factory, asset_id, **payload)
        if state == "RISK_NORMAL":
            reviewer = make_reviewer(factory)
            reviewers.append(reviewer.reviewer_id)
            submit(factory, reviewer, asset_id)
        with factory() as session:
            assert session.get(AssetRegistry, asset_id).risk_state == state
        return asset_id

    make.warn = warn
    yield make
    purge_asset_risk_rows(engine, asset_ids=assets, reviewer_ids=reviewers)


def gate(engine, asset_id, action=SHADOW_NEW_OPEN, **kwargs):
    with engine.connect() as connection:
        return evaluate_asset_risk_gate(
            connection, asset_id=asset_id, action=action, policy=POLICY, **kwargs)


def set_authorization(engine, asset_id, value):
    """Test-only: the code under test never writes authorization."""
    with engine.begin() as connection:
        connection.execute(text(
            "UPDATE asset_registry SET authorization_state = :v WHERE id = :a"),
            {"v": value, "a": asset_id})


EXPECTED = {
    "RISK_UNKNOWN": "BLOCKED",
    "RISK_NORMAL": ALLOWED_SHADOW_ONLY,
    "RISK_CAUTION": ALLOWED_SHADOW_WITH_CAUTION_LIMITS,
    "RISK_HIGH": "BLOCKED",
    "RISK_BLOCKED": "BLOCKED",
}


def test_every_risk_state_has_an_expected_decision():
    assert set(EXPECTED) == set(RISK_STATES)


@pytest.mark.integration
@pytest.mark.parametrize("state", RISK_STATES)
def test_shadow_new_open_per_risk_state(engine, make_asset, state):
    """Even a context inside every CAUTION limit cannot open a blocked state."""
    decision = gate(engine, make_asset(state), caution=WITHIN)
    assert decision["decision"] == EXPECTED[state], decision["reasons"]
    assert decision["risk_state"] == state
    assert decision["execution"] == "DISABLED"
    assert decision["live_eligible"] is False
    if EXPECTED[state] == "BLOCKED":
        assert f"risk_state:{state}" in decision["reasons"]
    else:
        assert decision["reasons"] == []
    if state == "RISK_CAUTION":
        assert decision["caution_limits"] == {
            "max_base_units": 1, "max_caution_positions": 1,
            "increase_allowed": False, "required_entry_quality": "GOOD",
            "label": "ASSET RISK CAUTION", "separate_statistics": True,
            "live_eligible": False,
        }
    else:
        assert decision["caution_limits"] is None


@pytest.mark.integration
@pytest.mark.parametrize("state", RISK_STATES)
def test_existing_actions_are_unchanged_per_risk_state(engine, make_asset, state):
    asset_id = make_asset(state)
    observe = gate(engine, asset_id, "SHADOW_OBSERVE")
    assert (observe["decision"], observe["reasons"], observe["basis"]) == (
        "ALLOWED", [], "shadow_observation_no_real_money_effect")
    for action in RISK_INCREASING:
        live = gate(engine, asset_id, action)
        assert live["decision"] == "BLOCKED"
        assert "policy_not_approved_for_mainnet" in live["reasons"]
        # The Shadow context never reaches a live or observation decision.
        now = datetime.now(UTC)
        assert gate(engine, asset_id, action, caution=WITHIN, now=now) == gate(
            engine, asset_id, action, now=now)
        if state == "RISK_NORMAL":
            assert live["reasons"] == LIVE_REASONS_ONLY_SHADOW
        elif state == "RISK_CAUTION":
            assert "risk_state:RISK_CAUTION:manual_review_required" in live["reasons"]
        else:
            assert f"risk_state:{state}" in live["reasons"]
    for action in RISK_REDUCING:
        assert gate(engine, asset_id, action)["decision"] == "ALLOWED"
    for action in ("SHADOW_OBSERVE", *RISK_INCREASING, *RISK_REDUCING):
        assert "caution_limits" not in gate(engine, asset_id, action)


@pytest.mark.integration
@pytest.mark.parametrize("authorization", AUTHORIZATION_STATES)
@pytest.mark.parametrize("state", ["RISK_NORMAL", "RISK_CAUTION"])
def test_only_a_revoked_authorization_blocks_a_new_open(
    engine, make_asset, state, authorization
):
    """The two states that can pass, across every authorization state."""
    asset_id = make_asset(state)
    set_authorization(engine, asset_id, authorization)
    decision = gate(engine, asset_id, caution=WITHIN)
    assert decision["authorization_state"] == authorization
    assert decision["live_eligible"] is False
    if authorization == "LIVE_AUTHORIZATION_REVOKED":
        assert decision["decision"] == "BLOCKED"
        assert decision["reasons"] == ["authorization:LIVE_AUTHORIZATION_REVOKED"]
    else:
        assert decision["decision"] == EXPECTED[state], decision["reasons"]


@pytest.mark.integration
@pytest.mark.parametrize("state", RISK_STATES)
def test_revocation_keeps_observation_and_exits_available(engine, make_asset, state):
    asset_id = make_asset(state)
    set_authorization(engine, asset_id, "LIVE_AUTHORIZATION_REVOKED")
    blocked = gate(engine, asset_id, caution=WITHIN)
    assert blocked["decision"] == "BLOCKED"
    assert "authorization:LIVE_AUTHORIZATION_REVOKED" in blocked["reasons"]
    for action in ("SHADOW_OBSERVE", *RISK_REDUCING):
        assert gate(engine, asset_id, action)["decision"] == "ALLOWED"
    for action in RISK_INCREASING:
        live = gate(engine, asset_id, action)
        assert live["decision"] == "BLOCKED"
        assert "authorization:LIVE_AUTHORIZATION_REVOKED" in live["reasons"]


@pytest.mark.integration
def test_caution_without_context_or_outside_limits_is_blocked(engine, make_asset):
    asset_id = make_asset("RISK_CAUTION")
    missing = gate(engine, asset_id)
    assert missing["decision"] == "BLOCKED"
    assert missing["reasons"] == ["caution_limit:context_required"]
    assert missing["caution_limits"]["max_base_units"] == 1
    second = gate(engine, asset_id, caution=replace(WITHIN, caution_positions=1))
    assert second["decision"] == "BLOCKED"
    assert second["reasons"] == ["caution_limit:max_one_caution_position"]


@pytest.mark.integration
def test_caution_still_needs_fresh_evidence(engine, make_asset):
    later = datetime.now(UTC) + timedelta(days=30)
    decision = gate(engine, make_asset("RISK_CAUTION"), caution=WITHIN, now=later)
    assert decision["decision"] == "BLOCKED"
    assert "critical_evidence:evidence_snapshot:expired" in decision["reasons"]


@pytest.mark.integration
def test_caution_with_unavailable_evidence_is_blocked(engine, factory, make_asset):
    asset_id = make_asset("RISK_CAUTION")
    seed_collector_evidence(factory, asset_id, book_payload=None)
    decision = gate(engine, asset_id, caution=WITHIN)
    assert decision["decision"] == "BLOCKED"
    assert "critical_evidence:check:SPREAD:UNAVAILABLE" in decision["reasons"]


@pytest.mark.integration
def test_normal_needs_a_current_certification(engine, make_asset):
    asset_id = make_asset("RISK_NORMAL")
    later = datetime.now(UTC) + timedelta(
        seconds=POLICY.certification_ttl_seconds + 60)
    expired = gate(engine, asset_id, now=later)
    assert expired["decision"] == "BLOCKED"
    assert "certification:expired" in expired["reasons"]
    # A RISK_NORMAL value without a signed record is never trusted.
    with engine.begin() as connection:
        connection.execute(text(
            "UPDATE asset_registry SET risk_coverage = '{}' WHERE id = :a"),
            {"a": asset_id})
    unsigned = gate(engine, asset_id)
    assert unsigned["decision"] == "BLOCKED"
    assert unsigned["reasons"] == ["certification:missing_or_legacy"]


@pytest.mark.integration
@pytest.mark.parametrize("state", ["RISK_NORMAL", "RISK_CAUTION"])
def test_hard_blocker_overrides_the_stored_state(engine, make_asset, state):
    asset_id = make_asset(state)
    make_asset.warn(asset_id, "SECURITY_RISK", "WARNING")
    with engine.begin() as connection:
        connection.execute(text(
            "UPDATE asset_registry SET risk_state = :s WHERE id = :a"),
            {"s": state, "a": asset_id})
    decision = gate(engine, asset_id, caution=WITHIN)
    assert decision["decision"] == "BLOCKED"
    assert "hard_blocker:SECURITY_RISK" in decision["reasons"]


@pytest.mark.integration
def test_unregistered_asset_is_blocked_for_new_open_only(engine):
    unknown = MARKET_IDENTIFIER_PREFIX + f"NOPE{uuid4().hex[:6]}"
    with engine.connect() as connection:
        opened, observed = (
            evaluate_asset_risk_gate(
                connection, market_identifier=unknown, action=action, caution=WITHIN)
            for action in (SHADOW_NEW_OPEN, "SHADOW_OBSERVE"))
    assert (opened["decision"], opened["reasons"]) == (
        "BLOCKED", ["asset_not_registered"])
    assert observed["decision"] == "ALLOWED"


@pytest.mark.integration
def test_policy_must_be_approved_for_shadow(engine, make_asset, monkeypatch):
    asset_id = make_asset("RISK_NORMAL")
    monkeypatch.setattr(
        asset_risk_policy, "SHADOW_APPROVED_POLICY_VERSIONS", frozenset())
    decision = gate(engine, asset_id)
    assert decision["decision"] == "BLOCKED"
    assert decision["reasons"] == ["policy_not_approved_for_shadow"]


@pytest.mark.integration
def test_risk_gate_endpoint_serves_the_action(engine, make_asset, monkeypatch):
    """The read-only route takes no CAUTION facts, so CAUTION fails closed."""
    token = "shadow-gate-test-token-0123456789"
    monkeypatch.setenv("BACKEND_SERVICE_TOKEN", token)
    get_settings.cache_clear()
    headers = {"Authorization": f"Bearer {token}"}
    try:
        with TestClient(create_app(get_settings())) as client:
            for state, expected in (("RISK_NORMAL", ALLOWED_SHADOW_ONLY),
                                    ("RISK_CAUTION", "BLOCKED"),
                                    ("RISK_UNKNOWN", "BLOCKED")):
                url = f"/service/assets/{make_asset(state)}/risk-gate"
                body = client.get(url, params={"action": SHADOW_NEW_OPEN},
                                  headers=headers).json()
                assert body["trading"] == "disabled"
                assert body["gate"]["decision"] == expected
                default = client.get(url, headers=headers).json()["gate"]
                assert default["action"] == "NEW_OPEN_LIVE"
                assert default["decision"] == "BLOCKED"
            missing = client.get(f"/service/assets/{uuid4()}/risk-gate",
                                 params={"action": SHADOW_NEW_OPEN}, headers=headers)
            assert missing.status_code == 404
    finally:
        get_settings.cache_clear()
